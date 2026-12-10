"""Comments on tasks: who may read, add, edit and delete them, saved mentions, and the log."""
import uuid

import pytest
from sqlalchemy import select

from app.db.models import CommentMention
from app.db.session import SessionLocal
from tests.api_fixtures import (
    Person,
    add_person,
    add_task,
    comment_logs,
    comment_rows,
    comments_url,
    create_comment,
    join,
    make_comment,
    make_project,
    make_workspace,
    mention,
    role_sql,
    set_archived,
)

CAN_SEE = "You can only mention people who can see this project."


class Setup:
    def __init__(self, ws_id, project, task, people):
        self.ws_id, self.project, self.task, self.p = ws_id, project, task, people

    def url(self, comment_id=None, task=None):
        return comments_url(self.ws_id, self.project, task or self.task, comment_id)


@pytest.fixture
def s(client, person, team):
    """Project roles: the team's manager manages it, its member and `writer` are members, its
    viewer and `reader` (a workspace member) are viewers. `idle` is a workspace member with no
    role in it, and `outsider` is in another workspace."""
    ws_id, p = team
    for name in ("writer", "reader", "idle"):
        p[name] = person(f"{name.title()} Person")
        join(client, ws_id, p["admin"], p[name], "member")
    p["outsider"] = person("Out Sider")
    make_workspace(client, p["outsider"])
    project = make_project(client, ws_id, p["admin"])["id"]
    for name, role in (("manager", "manager"), ("member", "member"), ("writer", "member"),
                       ("viewer", "viewer"), ("reader", "viewer")):
        add_person(ws_id, project, p[name], role)
    return Setup(ws_id, project, add_task(ws_id, project, None), p)


def saved_mentions(comment_id):
    with SessionLocal() as db:
        return sorted(str(u) for u in db.scalars(
            select(CommentMention.user_id).where(CommentMention.comment_id == uuid.UUID(comment_id))))


def edit(client, s: Setup, comment_id, by: Person, body):
    return client.patch(s.url(comment_id), json={"body": body}, headers=by.headers)


def remove(client, s: Setup, comment_id, by: Person):
    return client.delete(s.url(comment_id), headers=by.headers)


# ---------- who may do what ----------

def test_access_on_every_route(client, s):
    comment = make_comment(client, s.ws_id, s.project, s.task, s.p["member"])["id"]
    before = comment_rows(s.task)
    routes = [("GET", s.url(), None), ("POST", s.url(), {"body": "Hi"}),
              ("PATCH", s.url(comment), {"body": "Changed"}), ("DELETE", s.url(comment), None)]
    expected = {
        None: (401, 401, 401, 401),
        "outsider": (404, 404, 404, 404),
        "idle": (404, 404, 404, 404),  # no role in the project
        "viewer": (200, 403, 403, 403),  # workspace viewer
        "reader": (200, 403, 403, 403),  # project viewer
    }
    for who, codes in expected.items():
        headers = s.p[who].headers if who else {}
        got = tuple(client.request(m, url, json=body, headers=headers).status_code for m, url, body in routes)
        assert got == codes, who
    assert comment_rows(s.task) == before


@pytest.mark.parametrize("who", ["admin", "manager", "member"])
def test_editors_can_comment(client, s, who):
    r = create_comment(client, s.ws_id, s.project, s.task, s.p[who], "  Ready for review  ")
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["body"] == "Ready for review"
    assert out["author"] == {"user_id": s.p[who].id, "full_name": f"{'Sara Admin' if who == 'admin' else who.title() + ' Person'}"}
    assert (out["can_edit"], out["can_delete"], out["edited_at"]) == (True, True, None)
    assert client.get(s.url(), headers=s.p["reader"].headers).json() == [{**out, "can_edit": False, "can_delete": False}]


def test_task_must_be_live_and_in_the_project(client, s):
    other = make_project(client, s.ws_id, s.p["admin"], key="OTH")["id"]
    elsewhere = add_task(s.ws_id, other, None)
    deleted = add_task(s.ws_id, s.project, None, deleted=True)
    admin = s.p["admin"]
    for task in (elsewhere, deleted):
        assert client.get(s.url(task=task), headers=admin.headers).status_code == 404
        assert create_comment(client, s.ws_id, s.project, task, admin).status_code == 404
    assert comment_rows(elsewhere) == comment_rows(deleted) == []


def test_only_the_author_edits(client, s):
    comment = make_comment(client, s.ws_id, s.project, s.task, s.p["member"])["id"]
    for who in ("admin", "manager", "writer"):
        r = edit(client, s, comment, s.p[who], "Not yours")
        assert r.status_code == 403 and r.json()["detail"] == "You can only edit your own comments.", who
    assert client.get(s.url(), headers=s.p["admin"].headers).json()[0]["can_edit"] is False
    r = edit(client, s, comment, s.p["member"], "Changed")
    assert r.status_code == 200
    assert r.json()["body"] == "Changed" and r.json()["edited_at"] is not None


def test_who_deletes(client, s):
    def new():
        return make_comment(client, s.ws_id, s.project, s.task, s.p["member"])["id"]

    comment = new()
    r = remove(client, s, comment, s.p["writer"])  # another member
    assert r.status_code == 403 and r.json()["detail"] == "You can't delete this comment."
    for who in ("member", "admin", "manager"):
        comment = comment if who == "member" else new()
        assert remove(client, s, comment, s.p[who]).status_code == 204, who
        assert remove(client, s, comment, s.p[who]).status_code == 404  # already deleted
        assert edit(client, s, comment, s.p["member"], "Back").status_code == 404
    assert client.get(s.url(), headers=s.p["admin"].headers).json() == []
    assert all(deleted_at for _, _, _, deleted_at, _ in comment_rows(s.task))  # kept, but hidden


def test_comment_on_another_task_is_not_found(client, s):
    comment = make_comment(client, s.ws_id, s.project, s.task, s.p["member"])["id"]
    other = add_task(s.ws_id, s.project, None)
    url = s.url(comment, task=other)
    assert client.patch(url, json={"body": "X"}, headers=s.p["member"].headers).status_code == 404
    assert client.delete(url, headers=s.p["member"].headers).status_code == 404


def test_archived_project_refuses_every_write(client, s):
    comment = make_comment(client, s.ws_id, s.project, s.task, s.p["member"])["id"]
    set_archived(s.project)
    before = comment_rows(s.task)
    by = s.p["member"]
    assert create_comment(client, s.ws_id, s.project, s.task, by).status_code == 409
    assert edit(client, s, comment, by, "Changed").status_code == 409
    assert remove(client, s, comment, by).status_code == 409
    out = client.get(s.url(), headers=by.headers).json()
    assert (out[0]["can_edit"], out[0]["can_delete"]) == (False, False)
    assert comment_rows(s.task) == before


@pytest.mark.parametrize("body", ["   ", "x" * 10001, "a\x00b"])
def test_bad_body(client, s, body):
    assert create_comment(client, s.ws_id, s.project, s.task, s.p["member"], body).status_code == 422


def test_extra_fields_refused(client, s):
    r = client.post(s.url(), json={"body": "Hi", "author_id": s.p["admin"].id}, headers=s.p["member"].headers)
    assert r.status_code == 422


# ---------- mentions ----------

def test_mentions_are_saved_and_replaced(client, s):
    p = s.p
    body = f"{mention(p['viewer'])} and {mention(p['manager'])}, see {mention(p['viewer'])} @[not-an-id]"
    out = make_comment(client, s.ws_id, s.project, s.task, p["member"], body)
    assert out["body"] == body
    assert sorted(m["user_id"] for m in out["mentions"]) == sorted([p["viewer"].id, p["manager"].id])
    assert saved_mentions(out["id"]) == sorted([p["viewer"].id, p["manager"].id])

    r = edit(client, s, out["id"], p["member"], f"Only {mention(p['manager'])} {mention(p['admin'])}")
    assert r.status_code == 200
    assert saved_mentions(out["id"]) == sorted([p["manager"].id, p["admin"].id])

    # Someone who left the workspace is no longer listed; the UI shows "@former member".
    with SessionLocal() as db:
        db.execute(role_sql(s.ws_id, p["manager"], None))
        db.commit()
    listed = client.get(s.url(), headers=p["member"].headers).json()[0]["mentions"]
    assert [m["user_id"] for m in listed] == [p["admin"].id]


@pytest.mark.parametrize("who", ["idle", "outsider", "unknown"])
def test_only_people_who_can_see_the_project_can_be_mentioned(client, s, who):
    comment = make_comment(client, s.ws_id, s.project, s.task, s.p["member"])["id"]
    before, logs = comment_rows(s.task), len(comment_logs(s.project))
    target = f"@[{uuid.uuid4()}]" if who == "unknown" else mention(s.p[who])
    for r in (create_comment(client, s.ws_id, s.project, s.task, s.p["member"], f"Hi {target}"),
              edit(client, s, comment, s.p["member"], f"Hi {target}")):
        assert r.status_code == 409 and r.json()["detail"] == CAN_SEE
    assert comment_rows(s.task) == before
    assert len(comment_logs(s.project)) == logs


def test_too_many_mentions(client, s):
    body = " ".join(f"@[{uuid.uuid4()}]" for _ in range(21))
    r = create_comment(client, s.ws_id, s.project, s.task, s.p["member"], body)
    assert r.status_code == 409 and "20" in r.json()["detail"]
    assert comment_rows(s.task) == []


# ---------- activity log ----------

def test_log_rows_have_no_body(client, s):
    p = s.p
    comment = make_comment(client, s.ws_id, s.project, s.task, p["member"], f"Secret {mention(p['viewer'])}")["id"]
    edit(client, s, comment, p["member"], "Secret two")
    edit(client, s, comment, p["member"], "Secret two")  # no change: no row
    remove(client, s, comment, p["manager"])
    logs = comment_logs(s.project)
    assert [(log.action, log.changes) for log in logs] == [
        ("created", {"mentions": {"old": [], "new": [p["viewer"].id]}}),
        ("updated", {"edited": True, "mentions": {"old": [p["viewer"].id], "new": []}}),
        ("deleted", {}),
    ]
    assert all(str(log.entity_id) == comment and str(log.task_id) == s.task for log in logs)
    assert [str(log.actor_id) for log in logs] == [p["member"].id, p["member"].id, p["manager"].id]
    assert "Secret" not in repr([log.changes for log in logs])
