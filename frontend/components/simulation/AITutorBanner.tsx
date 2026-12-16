"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Sparkles, X } from "lucide-react";
import { f03Live, type TutorHintDecision } from "@/lib/simulation/f03-live";

type Props = {
  sessionId?: string;
  eventCount: number;
  chatTurnCount: number;
  paused: boolean;
  ended: boolean;
  mode: "training" | "test";
  language: "en" | "ar";
};

const AUTO_DISMISS_MS = 16000;
const INACTIVITY_POLL_MS = 15000;

/**
 * Compact, non-intrusive top-of-screen AI Tutor notification bar.
 * Reuses the simulation's existing `ydok-v2-glass` design tokens and never
 * interrupts controls, modals, or test-mode assessments.
 */
export default function AITutorBanner({
  sessionId,
  eventCount,
  chatTurnCount,
  paused,
  ended,
  mode,
  language,
}: Props) {
  const [hint, setHint] = useState<TutorHintDecision | null>(null);
  const dismissedRef = useRef<Set<string>>(new Set());
  const lastActivityAtRef = useRef<number>(0);
  const autoHideTimerRef = useRef<number | null>(null);
  const checkingRef = useRef(false);

  const clearAutoHide = useCallback(() => {
    if (autoHideTimerRef.current !== null) {
      window.clearTimeout(autoHideTimerRef.current);
      autoHideTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    setHint(null);
    dismissedRef.current = new Set();
    lastActivityAtRef.current = Date.now();
    clearAutoHide();
  }, [sessionId, clearAutoHide]);

  const pollTutor = useCallback(
    async (idleOverride?: number) => {
      if (!sessionId || paused || ended || mode === "test" || checkingRef.current) {
        return;
      }
      if (lastActivityAtRef.current === 0) {
        lastActivityAtRef.current = Date.now();
      }
      checkingRef.current = true;
      try {
        const idleSec =
          typeof idleOverride === "number"
            ? idleOverride
            : Math.max(0, (Date.now() - lastActivityAtRef.current) / 1000);
        const decision = await f03Live.tutorHint(
          sessionId,
          idleSec,
          Array.from(dismissedRef.current)
        );
        if (
          decision.should_notify &&
          decision.hint_id &&
          !dismissedRef.current.has(decision.hint_id) &&
          decision.hint_message
        ) {
          setHint(decision);
          clearAutoHide();
          autoHideTimerRef.current = window.setTimeout(() => {
            setHint((prev) => (prev?.hint_id === decision.hint_id ? null : prev));
          }, AUTO_DISMISS_MS);
        }
      } catch {
        // Silent failure: Tutor must never disrupt simulation flow.
      } finally {
        checkingRef.current = false;
      }
    },
    [sessionId, paused, ended, mode, clearAutoHide]
  );

  // Situation A: evaluate immediately after any new clinical action or dialogue turn.
  useEffect(() => {
    if (!sessionId || paused || ended || mode === "test") return;
    lastActivityAtRef.current = Date.now();
    if (eventCount <= 1 && chatTurnCount === 0) return;
    const t = window.setTimeout(() => {
      void pollTutor(1);
    }, 650);
    return () => window.clearTimeout(t);
  }, [sessionId, eventCount, chatTurnCount, paused, ended, mode, pollTutor]);

  // Situation B: periodic check for configurable stage inactivity.
  useEffect(() => {
    if (!sessionId || paused || ended || mode === "test") return;
    const id = window.setInterval(() => {
      void pollTutor();
    }, INACTIVITY_POLL_MS);
    return () => window.clearInterval(id);
  }, [sessionId, paused, ended, mode, pollTutor]);

  useEffect(() => clearAutoHide, [clearAutoHide]);

  if (!hint || !hint.should_notify || paused || ended || mode === "test") {
    return null;
  }

  const text =
    language === "ar" && hint.hint_message_ar
      ? hint.hint_message_ar
      : hint.hint_message;
  if (!text) return null;

  const isUrgent = hint.priority === "critical" || hint.hint_type === "clinical_priority";
  const isCorrective = hint.hint_type === "incorrect_action";

  const accentBorder = isUrgent
    ? "rgba(255, 138, 128, 0.72)"
    : isCorrective
      ? "rgba(244, 200, 132, 0.65)"
      : "rgba(145, 234, 209, 0.55)";

  const badgeLabel =
    language === "ar"
      ? isUrgent
        ? "أولوية إكلينيكية"
        : isCorrective
          ? "تنبيه الموجّه"
          : "إرشاد الموجّه الذكي"
      : isUrgent
        ? "Clinical Priority"
        : isCorrective
          ? "Clinical Guidance"
          : "AI Tutor";

  const dismiss = () => {
    clearAutoHide();
    if (hint.hint_id) {
      dismissedRef.current.add(hint.hint_id);
      if (sessionId) {
        void f03Live.dismissTutorHint(sessionId, hint.hint_id).catch(() => null);
      }
    }
    setHint(null);
  };

  return (
    <aside
      role="status"
      aria-live="polite"
      aria-label="AI Tutor guidance"
      dir={language === "ar" ? "rtl" : "ltr"}
      className="ydok-v2-glass"
      style={{
        position: "absolute",
        top: 80,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 12,
        width: "min(640px, calc(100vw - 160px))",
        borderRadius: 18,
        padding: "9px 14px",
        borderColor: accentBorder,
        display: "flex",
        alignItems: "center",
        gap: 10,
        fontSize: 12.5,
        lineHeight: 1.45,
        pointerEvents: "auto",
      }}
    >
      <span
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 5,
          padding: "3px 9px",
          borderRadius: 999,
          fontSize: 10.5,
          fontWeight: 700,
          whiteSpace: "nowrap",
          background: isUrgent
            ? "rgba(180, 52, 46, 0.42)"
            : isCorrective
              ? "rgba(176, 122, 38, 0.35)"
              : "rgba(52, 148, 122, 0.35)",
          color: isUrgent ? "#ffd7d3" : isCorrective ? "#ffe6b8" : "var(--v2-accent)",
        }}
      >
        <Sparkles size={13} />
        {badgeLabel}
      </span>
      <span style={{ flex: 1, minWidth: 0 }}>{text}</span>
      <button
        type="button"
        onClick={dismiss}
        aria-label={language === "ar" ? "إغلاق التلميح" : "Dismiss hint"}
        style={{
          border: 0,
          background: "transparent",
          padding: 4,
          borderRadius: 8,
          display: "grid",
          placeItems: "center",
          opacity: 0.78,
        }}
      >
        <X size={15} />
      </button>
    </aside>
  );
}
