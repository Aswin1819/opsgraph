import { Compass } from "lucide-react";
import Link from "next/link";
import { EmptyState } from "@/components/data-display";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";

export default function NotFound() {
  return (
    <Card className="mx-auto max-w-xl">
      <EmptyState
        icon={<Compass className="size-6" aria-hidden="true" />}
        title="Page not found"
        action={
          <Button asChild>
            <Link href="/">Back to the dashboard</Link>
          </Button>
        }
      >
        There&apos;s nothing at this address. Use the navigation above to find suppliers, pipelines
        or entity-resolution results.
      </EmptyState>
    </Card>
  );
}
