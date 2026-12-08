// Team API client: types for members and invitations, and teamApi calls.

import { api } from "@/lib/api";
import type { Role, Workspace } from "@/lib/workspace";

export interface Member {
  user_id: string;
  full_name: string;
  email: string;
  avatar_url: string | null;
  role: Role;
  joined_at: string;
}

export interface Invitation {
  id: string;
  email: string;
  role: Role;
  invited_by_name: string | null;
  created_at: string;
  expires_at: string;
}

/** Only returned when a link is created or renewed; the server keeps just a hash. */
export interface InvitationCreated extends Invitation {
  token: string;
}

export type InviteStatus = "open" | "expired" | "revoked" | "accepted";

export interface InvitePreview {
  workspace_id: string;
  workspace_name: string;
  inviter_name: string | null;
  email: string;
  role: Role;
  status: InviteStatus;
  expires_at: string;
}

/** Workspace roles. Each project also has its own roles: see `ProjectRole` in lib/projects.ts. */
export const ROLES: { role: Role; label: string; short: string; long: string }[] = [
  {
    role: "admin",
    label: "Admin",
    short: "Everything, incl. team and settings",
    long: "As an admin you can manage the team, settings and every project.",
  },
  {
    role: "manager",
    label: "Manager",
    short: "Invite members and viewers",
    long: "As a manager you can invite members and viewers. What you can do in a project depends on your role there.",
  },
  {
    role: "member",
    label: "Member",
    short: "Work in assigned projects",
    long: "As a member, what you can do in a project depends on your role there.",
  },
  {
    role: "viewer",
    label: "Viewer",
    short: "View assigned projects",
    long: "As a viewer you can see the projects you're added to, but not change them.",
  },
];

export const ROLE_LABEL: Record<Role, string> = {
  admin: "Admin",
  manager: "Manager",
  member: "Member",
  viewer: "Viewer",
};

/** Which invites each role can see, create, renew and revoke. The server checks this too. */
export const INVITE_ROLES: Record<Role, readonly Role[]> = {
  admin: ["admin", "manager", "member", "viewer"],
  manager: ["member", "viewer"],
  member: [],
  viewer: [],
};

/** "an admin", "a manager": for use inside a sentence. */
export function roleWithArticle(role: Role): string {
  return `${role === "admin" ? "an" : "a"} ${ROLE_LABEL[role].toLowerCase()}`;
}

/**
 * A second line that tells apart people with the same name, or null if none is needed.
 * Admins always see emails, and nobody else does. Others see the workspace role, plus the
 * date they joined if that's the same too.
 */
export function personDetail(
  members: ReadonlyMap<string, Member>,
  userId: string,
  showEmail: boolean,
): string | null {
  const member = members.get(userId);
  if (!member) return null;
  if (showEmail) return member.email;
  const sameName = [...members.values()].filter((m) => m.full_name === member.full_name);
  if (sameName.length < 2) return null;
  const role = `Workspace ${ROLE_LABEL[member.role].toLowerCase()}`;
  const sameRole = sameName.filter((m) => m.role === member.role);
  return sameRole.length < 2 ? role : `${role}, joined ${shortDate(member.joined_at)}`;
}

export const teamApi = {
  members: (ws: string) => api.get<Member[]>(`/workspaces/${ws}/members`),
  changeRole: (ws: string, userId: string, role: Role) =>
    api.patch<Member>(`/workspaces/${ws}/members/${userId}`, { role }),
  remove: (ws: string, userId: string) => api.delete(`/workspaces/${ws}/members/${userId}`),
  invitations: (ws: string) => api.get<Invitation[]>(`/workspaces/${ws}/invitations`),
  invite: (ws: string, email: string, role: Role) =>
    api.post<InvitationCreated>(`/workspaces/${ws}/invitations`, { email, role }),
  renew: (ws: string, id: string) => api.post<InvitationCreated>(`/workspaces/${ws}/invitations/${id}/renew`),
  revoke: (ws: string, id: string) => api.delete(`/workspaces/${ws}/invitations/${id}`),
  preview: (token: string) => api.get<InvitePreview>(`/invitations/${encodeURIComponent(token)}`),
  accept: (token: string) => api.post<Workspace>(`/invitations/${encodeURIComponent(token)}/accept`),
};

export function inviteUrl(token: string): string {
  return `${window.location.origin}/invite/${token}`;
}

/** "in 6 days", "in 3 hours", "expired". */
export function expiresIn(iso: string): string {
  const ms = new Date(iso).getTime() - Date.now();
  if (ms <= 0) return "expired";
  const hours = Math.max(1, Math.round(ms / 3_600_000));
  if (hours < 24) return `expires in ${hours} hour${hours === 1 ? "" : "s"}`;
  const days = Math.round(hours / 24);
  return `expires in ${days} day${days === 1 ? "" : "s"}`;
}

export function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}
