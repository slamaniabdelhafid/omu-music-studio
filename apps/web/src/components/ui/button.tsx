import { Button as ButtonPrimitive } from "@base-ui/react/button";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "cn";

// Buttons (D-046): pills. The primary action is the one solid white shape on black; secondary
// is a liquid-glass pill. A short press (scale 0.97) acknowledges every press, and transitions
// name their properties. Disabled buttons stay legible (explicit colours, no opacity): the
// label says why it's waiting.
const buttonVariants = cva(
  [
    "group/button inline-flex shrink-0 items-center justify-center gap-2 rounded-full border font-medium whitespace-nowrap select-none",
    "transition-[transform,background-color,border-color,color] duration-150 ease-[var(--ease-out)]",
    "active:not-disabled:scale-[0.97] disabled:pointer-events-none",
    "[&_svg]:pointer-events-none [&_svg]:shrink-0",
  ].join(" "),
  {
    variants: {
      variant: {
        primary:
          "border-transparent bg-white text-black hover:bg-white/85 disabled:border-n5 disabled:bg-n7 disabled:text-n2",
        secondary:
          "liquid-glass border-transparent text-n1 hover:bg-white/[0.06] disabled:text-n3",
        outline: "border-n4 bg-transparent text-n1 hover:bg-n7 disabled:border-n5 disabled:text-n3",
        ghost: "border-transparent bg-transparent text-n2 hover:bg-n7 hover:text-n1 disabled:text-n3",
        // Tools (D-134): the Studio's compact controls. Square-ish, quiet until hovered; a pressed
        // toggle (aria-pressed) is lit. Colour never means "primary" here.
        tool: "rounded-md border-transparent bg-transparent text-n2 hover:bg-n6 hover:text-n1 aria-pressed:bg-n6 aria-pressed:text-n1 disabled:text-n4",
        danger: "border-alert/50 bg-transparent text-alert hover:bg-alert/10 disabled:border-n5 disabled:text-n3",
      },
      size: {
        xs: "h-7 px-2 text-caption [&_svg]:size-4",
        sm: "h-8 px-3 text-small [&_svg]:size-4",
        md: "h-10 px-4 text-sm [&_svg]:size-[18px]",
        lg: "h-12 px-5 text-[0.9375rem] [&_svg]:size-5",
        icon: "size-9 [&_svg]:size-[18px]",
        "icon-sm": "size-8 [&_svg]:size-4",
      },
    },
    defaultVariants: { variant: "primary", size: "md" },
  },
);

function Button({
  className,
  variant,
  size,
  ...props
}: ButtonPrimitive.Props & VariantProps<typeof buttonVariants>) {
  return (
    <ButtonPrimitive
      data-slot="button"
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  );
}

export { Button, buttonVariants };
