"use client";

import { useEffect, useRef, type ReactNode } from "react";

/**
 * The sentence that says what a record waits for. When a command moves the record on, the sentence is read out,
 * and it takes the keyboard focus if the control that had it is gone.
 */
export function NextStep({ stage, children }: { stage: string; children: ReactNode }) {
  const sentenceRef = useRef<HTMLParagraphElement>(null);
  const shownStage = useRef(stage);

  useEffect(() => {
    if (shownStage.current !== stage && document.activeElement === document.body) sentenceRef.current?.focus();
    shownStage.current = stage;
  }, [stage]);

  return (
    <p ref={sentenceRef} className="case-next" aria-live="polite" tabIndex={-1}>
      {children}
    </p>
  );
}
