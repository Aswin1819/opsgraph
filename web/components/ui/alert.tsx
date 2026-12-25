import { cva, type VariantProps } from "class-variance-authority";
import { CircleAlert, CircleCheck, Info, TriangleAlert } from "lucide-react";
import type { ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/utils";

const alertVariants = cva(
  "flex w-full gap-2 rounded-lg border px-4 py-2 text-sm [&>svg]:mt-0.5 [&>svg]:size-4 [&>svg]:shrink-0",
  {
    variants: {
      tone: {
        info: "border-info/30 bg-info-soft text-info-soft-foreground",
        success: "border-success/30 bg-success-soft text-success-soft-foreground",
        warning: "border-warning/30 bg-warning-soft text-warning-soft-foreground",
        danger: "border-danger/30 bg-danger-soft text-danger-soft-foreground",
      },
    },
    defaultVariants: { tone: "info" },
  },
);

const ICON = { info: Info, success: CircleCheck, warning: TriangleAlert, danger: CircleAlert };

export function Alert({
  className,
  tone = "info",
  icon,
  children,
  ...props
}: ComponentProps<"div"> & VariantProps<typeof alertVariants> & { icon?: ReactNode }) {
  const Icon = ICON[tone ?? "info"];
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={cn(alertVariants({ tone }), className)}
      {...props}
    >
      {icon ?? <Icon aria-hidden="true" />}
      <div className="min-w-0 flex-1 space-y-1">{children}</div>
    </div>
  );
}

export function AlertTitle({ className, ...props }: ComponentProps<"p">) {
  return <p className={cn("font-semibold", className)} {...props} />;
}
