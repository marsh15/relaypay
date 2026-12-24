"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import type { ComponentProps } from "react";
import { withEnvironment } from "@/lib/console-redirect";

/** Adds the environment the operator is working in to a console path. */
export function useScopedPath(): (path: string) => string {
  const environment = useSearchParams().get("environment") ?? undefined;
  return (path) => withEnvironment(path, environment);
}

export function ScopedLink({
  href,
  ...props
}: Omit<ComponentProps<typeof Link>, "href"> & { href: string }) {
  const scoped = useScopedPath();
  return <Link href={scoped(href)} {...props} />;
}
