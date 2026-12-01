// Error box with a Try again button, for data that couldn't be loaded.

import { Button } from "@/components/ui/button";
import { FormAlert } from "@/components/ui/form";

export function LoadError({ title, body, onRetry }: { title: string; body: string; onRetry: () => void }) {
  return (
    <div className="flex flex-col items-start gap-3">
      <FormAlert title={title} body={body} />
      <Button variant="outline" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}
