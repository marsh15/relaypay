"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, useTransition, type ReactNode } from "react";
import { sendCommand } from "@/lib/console-command";

/**
 * The commands of one form: one at a time, answered in place, and the page is read again after a success.
 * A pressed button is disabled meanwhile, which drops the keyboard focus, so the answer picks it up.
 */
export function useCommand(csrfToken: string) {
  const router = useRouter();
  const answerRef = useRef<HTMLParagraphElement>(null);
  const [sending, setSending] = useState(false);
  const [refreshing, startRefresh] = useTransition();
  const [message, say] = useState("");
  const busy = sending || refreshing;

  useEffect(() => {
    if (message && !busy && document.activeElement === document.body) answerRef.current?.focus();
  }, [message, busy]);

  /** `said` words the success. Leave it out where the page itself then shows what happened. */
  async function send<T>(
    path: string,
    body: unknown,
    said: (value: T) => string = () => "",
    options?: { repeatable?: boolean },
  ): Promise<boolean> {
    setSending(true);
    say("");
    const result = await sendCommand<T>(path, csrfToken, body, options);
    setSending(false);
    say(result.ok ? said(result.value) : result.message);
    if (result.ok) startRefresh(() => router.refresh());
    return result.ok;
  }

  const answer: ReactNode = <p ref={answerRef} role="status" tabIndex={-1}>{message}</p>;
  return { busy, say, send, message, answer };
}
