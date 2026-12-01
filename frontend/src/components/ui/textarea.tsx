// Multi-line text field, styled like Input.

import * as React from "react"
import { cn } from "cn"

/** Pass `rows` for the starting height. Pass `aria-invalid` for the error border. */
function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return (
    <textarea
      data-slot="textarea"
      className={cn(
        "w-full min-w-0 resize-y rounded-lg border border-input bg-subtle px-3 py-2 text-sm text-foreground transition-colors outline-none placeholder:text-muted-foreground focus-visible:border-brand focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-60 read-only:border-border read-only:bg-muted aria-invalid:border-2 aria-invalid:border-brand aria-invalid:bg-background",
        className
      )}
      {...props}
    />
  )
}

export { Textarea }
