// The browser's own dropdown, styled like the other form fields.

import * as React from "react"
import { cn } from "cn"

function Select({ className, ...props }: React.ComponentProps<"select">) {
  return (
    <select
      data-slot="select"
      className={cn(
        "h-9 rounded-lg border border-input bg-subtle px-2.5 text-sm disabled:opacity-60",
        className
      )}
      {...props}
    />
  )
}

export { Select }
