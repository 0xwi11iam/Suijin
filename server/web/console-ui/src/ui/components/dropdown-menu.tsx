import { forwardRef, type ComponentProps, type ComponentPropsWithoutRef, type ComponentRef } from "react";
import { cn } from "../lib/utils.js";
import { DropdownMenu as KumoDropdownMenu } from "@cloudflare/kumo/components/dropdown";

// Position the portal itself above navigation, not just its popup child.
const Content = forwardRef<ComponentRef<typeof KumoDropdownMenu.Content>, ComponentPropsWithoutRef<typeof KumoDropdownMenu.Content>>(({ style, className, ...props }, ref) => (
  <KumoDropdownMenu.Content {...props} ref={ref} className={cn("ui-menu-surface ui-control-popup min-w-48 rounded-[var(--radius-menu,12px)] border-[length:var(--ui-frame-border-width,1px)] border-border bg-popover p-1 text-popover-foreground shadow-[var(--ui-panel-shadow,0_8px_24px_rgb(0_0_0_/_16%))]", className)} style={{ zIndex: 60, ...style }} />
));
Content.displayName = "DropdownMenuContent";
// LABEL SELF-WRAPS IN A GROUP (field 2026-12-08): Base UI throws
// "MenuGroupContext is missing" when a Label mounts outside <Menu.Group> — which
// crashed the whole app to a black page the moment a dropdown opened (the hero's
// Chat/Engagement selector). Wrapping here fixes every menu at once; nesting a
// Group inside an existing Group is harmless.
const Label = forwardRef<ComponentRef<typeof KumoDropdownMenu.Label>, ComponentPropsWithoutRef<typeof KumoDropdownMenu.Label>>(({ className, ...props }, ref) => (
  <KumoDropdownMenu.Group>
    <KumoDropdownMenu.Label {...props} ref={ref} className={cn("ui-menu-section", className)} />
  </KumoDropdownMenu.Group>
));
Label.displayName = "DropdownMenuLabel";
const Item = forwardRef<ComponentRef<typeof KumoDropdownMenu.Item>, ComponentPropsWithoutRef<typeof KumoDropdownMenu.Item>>(({ className, ...props }, ref) => <KumoDropdownMenu.Item {...props} ref={ref} className={cn("ui-menu-item", className)} />);
Item.displayName = "DropdownMenuItem";
export const DropdownMenu: typeof KumoDropdownMenu = Object.assign(
  function DropdownMenu(props: ComponentProps<typeof KumoDropdownMenu>) { return <KumoDropdownMenu {...props} />; },
  KumoDropdownMenu,
  { Content, Label, Item },
);
