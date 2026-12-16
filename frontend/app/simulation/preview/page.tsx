"use client";

import AIEvaluatorReport from "@/components/simulation/AIEvaluatorReport";
import F05ClinicalReview from "@/components/simulation/F05ClinicalReview";
import F05ClinicalWorkspace from "@/components/simulation/F05ClinicalWorkspace";
import type { F03Session } from "@/lib/simulation/f03-live";
import { f03Live, type F05PatientSummary } from "@/lib/simulation/f03-live";
import { useF03Session } from "@/lib/simulation/use-f03-session";
import { useF04PatientChat } from "@/lib/simulation/use-f04-patient-chat";
import { VoiceConversation, type VoiceState } from "@/lib/voice/voice-conversation";
import { startVoiceCapture } from "@/lib/voice/voice-capture";
import { openRealtime } from "@/lib/voice/voice-realtime";
import { VoiceTiming } from "@/lib/voice/voice-timing";
import { transcribeVoice, synthesizeVoice, realtimeToken } from "@/lib/voice/voice-api";
import { playVoiceAudio } from "@/lib/voice/voice-playback";
import { createClient } from "@/lib/supabase/client";
import Link from "next/link";

import {
  Activity,
  Bell,
  CalendarDays,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ClipboardList,
  Clock3,
  FlaskConical,
  Globe2,
  GraduationCap,
  HeartPulse,
  Home,
  Image as ImageIcon,
  LayoutDashboard,
  Menu, MessageCircle,
  Mic,
  Moon,
  Pause, Play, Send, Stethoscope,
  Sun,
  Thermometer,
  UserRound,
  Volume2, VolumeX,
  X
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
const styles = {
  "activeTool": "ydokpreview_activeTool",
  "assistantArea": "ydokpreview_assistantArea",
  "avatarIcon": "ydokpreview_avatarIcon",
  "body": "ydokpreview_body",
  "brand": "ydokpreview_brand",
  "brandSub": "ydokpreview_brandSub",
  "cardHeading": "ydokpreview_cardHeading",
  "chatDrawer": "ydokpreview_chatDrawer",
  "chatForm": "ydokpreview_chatForm",
  "child": "ydokpreview_child",
  "clinicWindow": "ydokpreview_clinicWindow",
  "clipboard": "ydokpreview_clipboard",
  "closeMini": "ydokpreview_closeMini",
  "demoLabel": "ydokpreview_demoLabel",
  "desk": "ydokpreview_desk",
  "dock": "ydokpreview_dock",
  "dockButton": "ydokpreview_dockButton",
  "drawer": "ydokpreview_drawer",
  "drawerDetail": "ydokpreview_drawerDetail",
  "drawerHeader": "ydokpreview_drawerHeader",
  "encounterCard": "ydokpreview_encounterCard",
  "endButton": "ydokpreview_endButton",
  "environment": "ydokpreview_environment",
  "examBed": "ydokpreview_examBed",
  "face": "ydokpreview_face",
  "fallback": "ydokpreview_fallback",
  "figure": "ydokpreview_figure",
  "figures": "ydokpreview_figures",
  "glass": "ydokpreview_glass",
  "greenDot": "ydokpreview_greenDot",
  "hair": "ydokpreview_hair",
  "hintBubble": "ydokpreview_hintBubble",
  "hintOrb": "ydokpreview_hintOrb",
  "iconButton": "ydokpreview_iconButton",
  "initials": "ydokpreview_initials",
  "keyboardIcon": "ydokpreview_keyboardIcon",
  "logTime": "ydokpreview_logTime",
  "message": "ydokpreview_message",
  "micCircle": "ydokpreview_micCircle",
  "modal": "ydokpreview_modal",
  "modalActions": "ydokpreview_modalActions",
  "modalOverlay": "ydokpreview_modalOverlay",
  "modeButton": "ydokpreview_modeButton",
  "mother": "ydokpreview_mother",
  "overlay": "ydokpreview_overlay",
  "patientCard": "ydokpreview_patientCard",
  "patientLine": "ydokpreview_patientLine",
  "photoReady": "ydokpreview_photoReady",
  "poster": "ydokpreview_poster",
  "previewTag": "ydokpreview_previewTag",
  "profile": "ydokpreview_profile",
  "railButton": "ydokpreview_railButton",
  "railSeparator": "ydokpreview_railSeparator",
  "root": "ydokpreview_root",
  "scenePhoto": "ydokpreview_scenePhoto",
  "sceneShade": "ydokpreview_sceneShade",
  "shelf": "ydokpreview_shelf",
  "status": "ydokpreview_status",
  "studentMessage": "ydokpreview_studentMessage",
  "subtle": "ydokpreview_subtle",
  "successIcon": "ydokpreview_successIcon",
  "timer": "ydokpreview_timer",
  "toast": "ydokpreview_toast",
  "toolChoice": "ydokpreview_toolChoice",
  "toolList": "ydokpreview_toolList",
  "toolRail": "ydokpreview_toolRail",
  "toolSelected": "ydokpreview_toolSelected",
  "topBar": "ydokpreview_topBar",
  "topCenter": "ydokpreview_topCenter",
  "transcript": "ydokpreview_transcript",
  "vitalGrid": "ydokpreview_vitalGrid",
  "vitalItem": "ydokpreview_vitalItem",
  "vitalName": "ydokpreview_vitalName",
  "vitalsDisclaimer": "ydokpreview_vitalsDisclaimer",
  "vitalsHeading": "ydokpreview_vitalsHeading",
  "vitalsPanel": "ydokpreview_vitalsPanel",
  "voiceButton": "ydokpreview_voiceButton",
  "voiceText": "ydokpreview_voiceText",
  "waveform": "ydokpreview_waveform",
} as const;

type ToolId = "investigations" | "imaging" | "examination" | "vitals" | "notes";
type ChatMessage = {
  id: number;
  role: "student" | "patient";
  text: string;
  time: string;
};

const tools = [
  { id: "investigations", label: "Investigations", Icon: FlaskConical },
  { id: "imaging", label: "Imaging", Icon: ImageIcon },
  { id: "examination", label: "Physical Examination", Icon: Stethoscope },
  { id: "vitals", label: "Vital Signs", Icon: HeartPulse },
  { id: "notes", label: "Encounter Notes", Icon: ClipboardList },
] as const;

const vitals = [
  { name: "Heart Rate", short: "HR", value: "--", unit: "bpm", Icon: HeartPulse },
  { name: "Respiratory Rate", short: "RR", value: "--", unit: "/min", Icon: Activity },
  { name: "Temperature", short: "Temp", value: "--", unit: "°C", Icon: Thermometer },
  { name: "Blood Pressure", short: "BP", value: "--", unit: "mmHg", Icon: HeartPulse },
  { name: "Oxygen Saturation", short: "SpO₂", value: "--", unit: "%", Icon: Activity },
];

// Only show measurements the student has actually requested and the server saved.
// Never derive vital values from a private case blueprint or a placeholder.
function savedVital(session: F03Session | null, short: string): { value: string; unit?: string } | null {
  if (!session) return null;
  const aliases: Record<string, string[]> = {
    HR: ["heart_rate", "pulse", "pulse_rate", "hr"],
    RR: ["respiratory_rate", "respiration_rate", "rr"],
    Temp: ["temperature", "body_temperature", "temp"],
    BP: ["blood_pressure", "bp"],
    "SpO₂": ["oxygen_saturation", "spo2", "spo_2", "o2_saturation"],
  };
  const normalize = (name: string) => name.toLowerCase().replace(/[^a-z0-9]/g, "");
  const choices = new Set((aliases[short] ?? []).map(normalize));
  for (const event of [...session.events].reverse()) {
    if (event.event_type !== "examination_requested" ||
        event.details.available === false || event.details.repeated === true) continue;
    const result = event.details.result;
    if (!result || typeof result !== "object" || Array.isArray(result)) continue;
    const values = result as Record<string, unknown>;
    const names = [String(event.details.name ?? ""), String(values.label ?? "")];
    if (!names.some((name) => choices.has(normalize(name)))) continue;
    const value = values.value;
    if ((typeof value !== "string" && typeof value !== "number") || String(value).trim() === "") continue;
    return { value: String(value), unit: typeof values.unit === "string" ? values.unit : undefined };
  }
  return null;
}

function formatTime(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

export default function SimulationPreview() {
  const {
    session: liveSession,
    caseCode,
    mode,
    elapsed,
    paused,
    ended,
    busy,
    error: liveError,
    runAction,
    finish,
    restart,
  } = useF03Session();
  const [toolsOpen, setToolsOpen] = useState(false);
  const [toolPanelOpen, setToolPanelOpen] = useState(false);
  const [studentName, setStudentName] = useState("Student");
  const [selectedTool, setSelectedTool] = useState<ToolId>("examination");
  const [chatOpen, setChatOpen] = useState(false);
  const [confirmEnd, setConfirmEnd] = useState(false);
  const [sceneLoaded, setSceneLoaded] = useState(false);
  const [diagnosisText, setDiagnosisText] = useState("");
  const [planText, setPlanText] = useState("");
  const [patientOpen, setPatientOpen] = useState(false);
  const [vitalsOpen, setVitalsOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [seenActivity, setSeenActivity] = useState(0);
  const [profileOpen, setProfileOpen] = useState(false);
  const [language, setLanguage] = useState<"en" | "ar">("en");
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [soundEnabled, setSoundEnabled] = useState(true);
  const [patientInfo, setPatientInfo] = useState<F05PatientSummary | null>(null);
  const [patientInfoError, setPatientInfoError] = useState("");
  const [baselineVitals, setBaselineVitals] = useState<Record<string, { value: string; unit: string }>>({});
  const [baselineVitalsError, setBaselineVitalsError] = useState("");
  const [animatedReply, setAnimatedReply] = useState<{ id: string; text: string } | null>(null);
  const [shownReplyChars, setShownReplyChars] = useState(0);
  const awaitingReplyCountRef = useRef<number | null>(null);
  const replySoundPlayedRef = useRef("");
  const [voicePanelOpen, setVoicePanelOpen] = useState(false);
  const [voiceTabPaused, setVoiceTabPaused] = useState(false);
  const [voiceConsent, setVoiceConsent] = useState(false);
  const [manualReview, setManualReview] = useState(false);
  const [recognition, setRecognition] = useState("batch");
  const recognitionRun = useRef("batch");
  const diagnosticConsent = useRef(false);
  const [diagnosticsEnabled, setDiagnosticsEnabled] = useState(false);
  const [voiceTrace, setVoiceTrace] = useState<{id:string; fields:Record<string,string>}[]>([]);
  const [voiceState, setVoiceState] = useState<VoiceState>({phase:"idle", transcript:"", error:""});
  const voiceRef = useRef<VoiceConversation | null>(null);
  // Ephemeral, session-scoped clips. No storage, provider request, or chat POST on replay.
  const [replayCache, setReplayCache] = useState<{sessionId: string; clips: Map<string, {blob: Blob; turnId: string}>} | null>(null);
  const replayAbortRef = useRef<AbortController | null>(null);
  const [replaying, setReplaying] = useState<string | null>(null);
  const [replayError, setReplayError] = useState("");
  const audioRef = useRef<AudioContext | null>(null);
  const enteredRef = useRef("");
  const endedRef = useRef("");
  const tickedRef = useRef(-1);

  // F04_PREVIEW_CHAT_V07: patient chat belongs to the current F03 session.
  const sessionId = liveSession?.session_id;
  const patientChat = useF04PatientChat(sessionId);
  const chatTailRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (chatOpen) chatTailRef.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [chatOpen, patientChat.messages.length]);
  const canChat = Boolean(liveSession) && !paused && !ended && !busy;
  const voiceActive = voiceState.phase !== "idle" && voiceState.phase !== "error";
  const deadlineReached = mode === "test" && typeof liveSession?.duration_minutes === "number" && liveSession.duration_minutes > 0 && elapsed >= liveSession.duration_minutes * 60;
  const canVoice = soundEnabled && canChat && !deadlineReached && !confirmEnd && !toolPanelOpen && !chatOpen;
  const canStartVoice = canVoice && !patientChat.sending && !patientChat.loading && !patientChat.draft.trim();
  const canReplay = soundEnabled && Boolean(sessionId) && chatOpen && canChat && !deadlineReached && !confirmEnd && !toolPanelOpen && !patientChat.sending;
  useEffect(() => {
    setReplayCache(null);
    setReplayError("");
    return () => { replayAbortRef.current?.abort(); replayAbortRef.current = null; };
  }, [sessionId]);
  useEffect(() => {
    if (!canReplay) {
      replayAbortRef.current?.abort();
      replayAbortRef.current = null;
      setReplaying(null);
      setReplayError("");
    }
    if (ended || deadlineReached) setReplayCache(null);
  }, [canReplay, ended, deadlineReached]);
  useEffect(() => {
    const stopHidden = () => {
      if (document.hidden) {
        replayAbortRef.current?.abort();
        replayAbortRef.current = null;
        setReplaying(null);
      }
    };
    const stopReplay = () => replayAbortRef.current?.abort();
    window.addEventListener("pagehide", stopReplay);
    document.addEventListener("visibilitychange", stopHidden);
    return () => {
      window.removeEventListener("pagehide", stopReplay);
      document.removeEventListener("visibilitychange", stopHidden);
    };
  }, []);
  // Read current session/permissions at every async boundary, not a stale render.
  const voiceLatest = useRef({sessionId, canVoice, canStartVoice, patientChat});
  voiceLatest.current = {sessionId, canVoice, canStartVoice, patientChat};
  useEffect(() => {
    setVoicePanelOpen(false);
    setVoiceTabPaused(false);
    setVoiceConsent(false);
    setManualReview(false);
    setRecognition("batch");
    diagnosticConsent.current = false;
    setDiagnosticsEnabled(false);
    setVoiceTrace([]);
    setVoiceState({phase:"idle", transcript:"", error:""});
    if (!sessionId) return;
    let disposed = false;
    const allowed = () => !disposed && voiceLatest.current.sessionId === sessionId && voiceLatest.current.canVoice && !document.hidden;
    const controller = new VoiceConversation({
      diagnosticForTurn: id => {
        if (process.env.NODE_ENV !== "development" || !diagnosticConsent.current || !allowed()) return;
        return (field, value) => {
          if (!diagnosticConsent.current || !allowed()) return;
          setVoiceTrace(rows => {
            const existing = rows.find(row => row.id === id);
            return [...rows.filter(row => row.id !== id), {id, fields:{...existing?.fields, [field]:value}}].slice(-2);
          });
        };
      },
      sessionId, canContinue: allowed,
      capture: startVoiceCapture,
      realtime: (signal, partial, fatal, turnId, diagnose) => recognitionRun.current === "batch" ? undefined : openRealtime(s => realtimeToken(sessionId, s, turnId), signal, partial, fatal, recognitionRun.current === "mixed", diagnose),
      transcribe: (wav, signal, turnId, diagnose) => transcribeVoice(sessionId, wav, signal, turnId, diagnose),
      send: async (content, turnId) => {
        if (!allowed()) return null;
        // Canonical text is shown immediately in voice mode; no competing typewriter cue.
        awaitingReplyCountRef.current = null;
        setAnimatedReply(null);
        setShownReplyChars(0);
        return voiceLatest.current.patientChat.sendContent(content, allowed(), turnId);
      },
      synthesize: async (reply, signal, turnId) => {
        const source = await synthesizeVoice(reply, signal, turnId);
        signal.throwIfAborted();
        const onComplete = (blob: Blob) => {
          if (signal.aborted || !allowed()) return;
          const key = reply.client_message_id;
          setReplayCache(previous => {
            const clips = new Map(previous?.sessionId === sessionId ? previous.clips : undefined);
            clips.delete(key);
            clips.set(key, {blob, turnId});
            // Limit cache to 12 distinct exchanges or 16 MiB, whichever comes first.
            let bytes = Array.from(clips.values()).reduce((sum, item) => sum + item.blob.size, 0);
            while (clips.size > 12 || bytes > 16 * 1024 * 1024) {
              const first = clips.keys().next().value;
              if (first === undefined) break;
              bytes -= clips.get(first)!.blob.size;
              clips.delete(first);
            }
            return {sessionId, clips};
          });
        };
        return {stream: source, onComplete};
      },
      play: playVoiceAudio,
      onState: state => { if (!disposed) setVoiceState(state); },
    });
    voiceRef.current = controller;
    const onVisibility = () => {
      if (!document.hidden) return;
      const state = controller.snapshot;
      if (state.phase === "idle" || state.phase === "error") return;
      // Preserve a reviewed but unsent question. An in-flight canonical POST
      // may still commit; the chat hook owns its success/failure and draft.
      if (state.phase === "review" && state.transcript.trim()) {
        voiceLatest.current.patientChat.setDraft(state.transcript);
      }
      controller.stop();
      setVoiceTabPaused(true);
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") { controller.stop(); setVoicePanelOpen(false); }
    };
    document.addEventListener("visibilitychange", onVisibility);
    const onPageHide = () => controller.stop();
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("keydown", onEscape);
    return () => {
      disposed = true;
      controller.stop();
      if (voiceRef.current === controller) voiceRef.current = null;
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("keydown", onEscape);
    };
  }, [sessionId, mode]);
  useEffect(() => {
    if (!canVoice) { voiceRef.current?.stop(); setVoicePanelOpen(false); setVoiceTabPaused(false); }
  }, [canVoice]);
  // The patient can be questioned at any point during an active session.
  const latestPatientReply = [...patientChat.messages].reverse().find((item) => item.role === "patient")?.content;


  const studentInitials = studentName
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => Array.from(part)[0]?.toUpperCase() ?? "")
    .join("") || "ST";

  useEffect(() => {
    let cancelled = false;
    const supabase = createClient();

    void supabase.auth.getUser().then(({ data, error }) => {
      if (cancelled) return;
      const user = data.user;
      if (error || !user) {
        setStudentName("Student");
        return;
      }
      const meta = user.user_metadata ?? {};
      const name = [meta.full_name, meta.name, meta.display_name]
        .find((value) => typeof value === "string" && value.trim());

      setStudentName(
        typeof name === "string"
          ? name.trim()
          : user.email?.split("@")[0] || "Student"
      );
    }).catch(() => {
      if (!cancelled) setStudentName("Student");
    });

    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setToolsOpen(false);
      setToolPanelOpen(false);
      setChatOpen(false);
      setPatientOpen(false);
      setVitalsOpen(false);
      setNotificationsOpen(false);
      setProfileOpen(false);
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);





  const tr = (en: string, ar: string) => language === "ar" ? ar : en;

  // Theme/language/audio settings are local UI preferences, not part of the clinical session.
  useEffect(() => {
    try {
      const savedLanguage = localStorage.getItem("yadok:simulation:lang");
      const savedTheme = localStorage.getItem("yadok:simulation:theme");
      const savedSound = localStorage.getItem("yadok:simulation:sound");
      if (savedLanguage === "ar" || savedLanguage === "en") setLanguage(savedLanguage);
      if (savedTheme === "light" || savedTheme === "dark") setTheme(savedTheme);
      if (savedSound === "off") setSoundEnabled(false);
    } catch { /* Storage can be disabled by user settings. */ }
  }, []);

  function chooseLanguage(value: "en" | "ar") {
    setLanguage(value);
    try { localStorage.setItem("yadok:simulation:lang", value); } catch { /* optional */ }
  }
  function chooseTheme(value: "dark" | "light") {
    setTheme(value);
    try { localStorage.setItem("yadok:simulation:theme", value); } catch { /* optional */ }
  }
  function chooseSound(value: boolean) {
    if (!value) { voiceRef.current?.stop(); replayAbortRef.current?.abort(); }
    setSoundEnabled(value);
    try { localStorage.setItem("yadok:simulation:sound", value ? "on" : "off"); } catch { /* optional */ }
  }

  // Public, authenticated, session-owned patient demographics only. Never fetch a raw blueprint.
  useEffect(() => {
    if (!sessionId) { setPatientInfo(null); return; }
    let cancelled = false;
    setPatientInfo(null);
    setPatientInfoError("");
    void f03Live.patientSummary(sessionId).then((info) => {
      if (!cancelled) setPatientInfo(info);
    }).catch((error: unknown) => {
      if (!cancelled) setPatientInfoError(error instanceof Error ? error.message : "Patient information unavailable.");
    });
    return () => { cancelled = true; };
  }, [sessionId]);

  // Baseline vitals are exposed by an authenticated, session-owned, vitals-only API.
  // The server does not mark any clinical examination as requested for this display.
  useEffect(() => {
    if (!sessionId) { setBaselineVitals({}); setBaselineVitalsError(""); return; }
    let cancelled = false;
    setBaselineVitals({});
    setBaselineVitalsError("");
    void f03Live.baselineVitals(sessionId).then((values) => {
      if (!cancelled) setBaselineVitals(values);
    }).catch((error: unknown) => {
      if (!cancelled) setBaselineVitalsError(error instanceof Error ? error.message : "Vitals unavailable.");
    });
    return () => { cancelled = true; };
  }, [sessionId]);

  // All four cues are client-side only and cannot influence the server's test deadline.
  // Browsers may block sounds until the student first interacts with this page.
  function playCue(kind: "enter" | "tick" | "end" | "reply") {
    if (!soundEnabled) return;
    try {
      const context = audioRef.current ?? new window.AudioContext();
      audioRef.current = context;
      void context.resume().catch(() => { /* Browser autoplay restriction. */ });
      const tones = kind === "enter" ? [620, 780, 930]
        : kind === "end" ? [740, 490, 330]
        : kind === "reply" ? [690, 925] : [880];
      const spacing = kind === "tick" ? 0 : kind === "reply" ? .10 : .13;
      const duration = kind === "tick" ? .065 : .14;
      tones.forEach((frequency, i) => {
        const start = context.currentTime + i * spacing;
        const oscillator = context.createOscillator();
        const gain = context.createGain();
        oscillator.type = kind === "tick" ? "square" : "sine";
        oscillator.frequency.value = frequency;
        gain.gain.setValueAtTime(.0001, start);
        gain.gain.exponentialRampToValueAtTime(kind === "tick" ? .065 : .075, start + .012);
        gain.gain.exponentialRampToValueAtTime(.0001, start + duration);
        oscillator.connect(gain); gain.connect(context.destination);
        oscillator.start(start); oscillator.stop(start + duration + .02);
      });
    } catch { /* Audio is unavailable in some browser environments. */ }
  }

  useEffect(() => {
    if (!sessionId) return;
    if (enteredRef.current !== sessionId) {
      enteredRef.current = sessionId;
      if (!ended) playCue("enter");
    }
    // Intentionally depend on session identity/status; audio settings only affect future cues.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  useEffect(() => {
    if (!sessionId || !ended || endedRef.current === sessionId) return;
    endedRef.current = sessionId;
    playCue("end");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, ended]);

  function closeVoice() {
    voiceRef.current?.stop();
    setVoicePanelOpen(false);
    setVoiceTabPaused(false);
  }
  function startVoice() {
    if (!voiceConsent || !voiceLatest.current.canStartVoice || document.hidden) return;
    replayAbortRef.current?.abort();
    setVoiceTabPaused(false);
    patientChat.dismissSendError();
    // Direct click preserves the browser's microphone/audio user activation.
    recognitionRun.current = recognition;
    voiceRef.current?.start({consent:voiceConsent, autoSend:!manualReview});
  }
  function toggleVoice() {
    if (voiceRef.current?.snapshot.phase === "patient-speaking") { voiceRef.current.interrupt(); return; }
    if (voicePanelOpen) { closeVoice(); return; }
    if (!canVoice || patientChat.sending || patientChat.loading) return;
    setVoicePanelOpen(true);
  }
  useEffect(() => () => {
    if (audioRef.current) { void audioRef.current.close().catch(() => {}); audioRef.current = null; }
  }, []);

  const activity = (liveSession?.events ?? []).slice(-5).reverse();

  const hasTestDeadline = mode === "test" && typeof liveSession?.duration_minutes === "number" && liveSession.duration_minutes > 0;
  const remainingSeconds = hasTestDeadline ? Math.max(0, liveSession!.duration_minutes! * 60 - elapsed) : elapsed;
  const time = formatTime(remainingSeconds);
  useEffect(() => {
    if (!hasTestDeadline || ended || !sessionId || remainingSeconds > 10 || remainingSeconds < 1) {
      tickedRef.current = -1;
      return;
    }
    if (tickedRef.current !== remainingSeconds) {
      tickedRef.current = remainingSeconds;
      playCue("tick");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasTestDeadline, remainingSeconds, ended, sessionId]);
  const activeTool = tools.find((tool) => tool.id === selectedTool) ?? tools[0];
  const vitalReadings = vitals.map((vital) => ({
    ...vital,
    recorded: savedVital(liveSession, vital.short) ?? baselineVitals[vital.short] ?? null,
  }));

  function resetPreview() {
    closeVoice();
    restart();
  }


  const displayMessages: ChatMessage[] = patientChat.messages.map((message, index) => ({
    id: index,
    role: message.role,
    text: message.content,
    time: "Saved",
  }));

  function replayKey(index: number): string | null {
    const current = patientChat.messages[index];
    return current?.role === "patient" ? current.client_message_id ?? null : null;
  }
  function cachedClip(index: number) {
    const key = replayKey(index);
    return key && replayCache?.sessionId === sessionId ? replayCache?.clips.get(key) : undefined;
  }
  async function replayPatient(index: number) {
    const key = replayKey(index);
    const clip = cachedClip(index);
    if (!canReplay || document.hidden || !key || !clip) return;
    const wasPlaying = replaying === key;
    replayAbortRef.current?.abort();
    replayAbortRef.current = null;
    setReplaying(null);
    setReplayError("");
    if (wasPlaying) return;
    voiceRef.current?.stop();
    const controller = new AbortController();
    replayAbortRef.current = controller;
    setReplaying(key);
    try {
      await playVoiceAudio(clip.blob, controller.signal, new VoiceTiming(clip.turnId));
    } catch (cause) {
      if (!controller.signal.aborted && replayAbortRef.current === controller)
        setReplayError(cause instanceof Error ? cause.message : "Audio playback failed.");
    } finally {
      if (replayAbortRef.current === controller) {
        replayAbortRef.current = null;
        setReplaying(null);
      }
    }
  }

  // F04 returns the complete text from POST; typewriter reveals those confirmed
  // characters progressively. This is a presentation effect, not network streaming.
  async function sendPatientQuestion() {
    const phase = voiceRef.current?.snapshot.phase;
    if (!canChat || (phase && phase !== "idle" && phase !== "error") || patientChat.sending || !patientChat.draft.trim()) return;
    awaitingReplyCountRef.current = patientChat.messages.filter((m) => m.role === "patient").length;
    setAnimatedReply(null);
    setShownReplyChars(0);
    const sent = await patientChat.send(canChat);
    if (!sent) awaitingReplyCountRef.current = null;
  }

  useEffect(() => {
    awaitingReplyCountRef.current = null;
    setAnimatedReply(null);
    setShownReplyChars(0);
    replySoundPlayedRef.current = "";
  }, [sessionId]);

  useEffect(() => {
    const previous = awaitingReplyCountRef.current;
    if (previous === null || !sessionId) return;
    const replies = patientChat.messages.filter((m) => m.role === "patient");
    if (replies.length <= previous) return;
    const last = replies[replies.length - 1];
    awaitingReplyCountRef.current = null;
    setAnimatedReply({ id: `${sessionId}:${replies.length}`, text: last.content });
    setShownReplyChars(0);
  }, [patientChat.messages, sessionId]);

  useEffect(() => {
    if (!animatedReply) return;
    const characters = Array.from(animatedReply.text);
    if (characters.length === 0) return;
    // Keep long answers readable without making the student wait indefinitely.
    const step = Math.max(1, Math.ceil(characters.length / 160));
    const interval = window.setInterval(() => {
      setShownReplyChars((previous) => {
        const next = Math.min(characters.length, previous + step);
        if (next >= characters.length) window.clearInterval(interval);
        return next;
      });
    }, 25);
    return () => window.clearInterval(interval);
  }, [animatedReply]);

  const replyLength = animatedReply ? Array.from(animatedReply.text).length : 0;
  const replyTyping = Boolean(animatedReply && shownReplyChars < replyLength);
  const replyShown = animatedReply ? Array.from(animatedReply.text).slice(0, shownReplyChars).join("") : latestPatientReply ?? "";
  useEffect(() => {
    if (!animatedReply || shownReplyChars < replyLength || replySoundPlayedRef.current === animatedReply.id) return;
    replySoundPlayedRef.current = animatedReply.id;
    playCue("reply");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [animatedReply, shownReplyChars, replyLength]);

  const lastPatientIndex = patientChat.messages.findLastIndex((message) => message.role === "patient");

  function openPatientChat() {
    closeVoice();
    setChatOpen(true);
    if (sessionId) void patientChat.retryRefresh();
  }

  return (
    <main className={`${styles.root} ydok-v2 ydok-v2--${theme}`} lang={language}>
      <link rel="stylesheet" href="/simulation/preview-ui.css" />
      <link rel="stylesheet" href="/voice/voice-panel.css" />
      <link rel="stylesheet" href="/simulation/f05-workspace.css" />
      <link rel="stylesheet" href="/simulation/f04-inline-chat-v08.css" />
      <link rel="stylesheet" href="/simulation/ya-dok-scene-v2.css" />
      <div className="ydok-v2-photo" aria-hidden="true" />
      <div className="ydok-v2-vignette" aria-hidden="true" />

      <header className="ydok-v2-top">
        <Link className="ydok-v2-home ydok-v2-glass" href="/dashboard" title={tr("Dashboard", "لوحة التحكم")} aria-label={tr("Dashboard", "لوحة التحكم")}><Home size={20}/></Link>
        <div className="ydok-v2-brand ydok-v2-glass">
          <img src="/brand/yadok-logo.png" alt="YA-DOK" className="ydok-v2-logo" />
          <span className="ydok-v2-brand-divider"/>
          <span className="ydok-v2-brand-sub">{tr("Clinical Simulation", "المحاكاة الإكلينيكية")}</span>
        </div>
        <div className="ydok-v2-top-center">
          <span className="ydok-v2-pill ydok-v2-glass"><i className="ydok-v2-dot"/>{!liveSession ? tr("Connecting", "جار الاتصال") : ended ? tr("Completed", "انتهت الجلسة") : paused ? tr("Paused", "متوقف مؤقتًا") : tr("In Session", "داخل الجلسة")}</span>
          <span className="ydok-v2-pill ydok-v2-mode"><GraduationCap size={17}/>{mode === "test" ? tr("TEST MODE", "وضع الاختبار") : tr("TRAIN MODE", "وضع التدريب")}</span>
          <span className={`ydok-v2-pill ydok-v2-clock ydok-v2-glass ${hasTestDeadline && !ended && remainingSeconds <= 60 ? "is-warning" : ""} ${hasTestDeadline && !ended && remainingSeconds <= 10 ? "is-critical" : ""}`}><Clock3 size={17}/><strong>{time}</strong><small>{hasTestDeadline ? tr("Remaining", "متبقي") : tr("Elapsed", "المنقضي")}</small></span>
        </div>
        <div className="ydok-v2-top-actions">
          <div className="ydok-v2-pop-anchor">
            <button type="button" className="ydok-v2-round ydok-v2-glass" aria-label={tr("Session notifications", "إشعارات الجلسة")} title={tr("Session notifications", "إشعارات الجلسة")} aria-expanded={notificationsOpen} onClick={() => {setNotificationsOpen(v=>!v);setSeenActivity(liveSession?.events.length??0);setProfileOpen(false);}}><Bell size={19}/>{(liveSession?.events.length??0)>seenActivity&&<i className="ydok-v2-red-dot"/>}</button>
            {notificationsOpen&&<section className="ydok-v2-popover ydok-v2-glass" aria-label="Session notifications"><strong>{tr("Session Activity", "نشاط الجلسة")}</strong>{activity.length===0 ? <p>{tr("No activity recorded yet.", "لا يوجد نشاط مسجل بعد.")}</p> : activity.map((event, i) => <p key={event.event_id||i}><small>{new Date(event.timestamp).toLocaleTimeString(language === "ar" ? "ar-EG" : "en-GB",{hour:"2-digit",minute:"2-digit"})}</small>{event.event_type.replace(/_/g," ")}</p>)}</section>}
          </div>
          <div className="ydok-v2-language ydok-v2-glass" aria-label="Language controls"><Globe2 size={17}/><button type="button" onClick={()=>chooseLanguage("ar")} aria-pressed={language==="ar"} className={language==="ar"?"selected":""}>عربي</button><button type="button" onClick={()=>chooseLanguage("en")} aria-pressed={language==="en"} className={language==="en"?"selected":""}>EN</button></div>
          <div className="ydok-v2-theme ydok-v2-glass" aria-label="Appearance"><button type="button" aria-label="Light mode" aria-pressed={theme==="light"} className={theme==="light"?"selected":""} onClick={()=>chooseTheme("light")}><Sun size={19}/></button><button type="button" aria-label="Dark mode" aria-pressed={theme==="dark"} className={theme==="dark"?"selected":""} onClick={()=>chooseTheme("dark")}><Moon size={18}/></button></div>
          <button type="button" className="ydok-v2-sound ydok-v2-round ydok-v2-glass" aria-label={soundEnabled?tr("Mute session sounds", "كتم أصوات الجلسة"):tr("Enable session sounds", "تفعيل أصوات الجلسة")} aria-pressed={soundEnabled} onClick={()=>chooseSound(!soundEnabled)} title={soundEnabled?tr("Mute sounds", "كتم الصوت"):tr("Enable sounds", "تفعيل الصوت")}>{soundEnabled?<Volume2 size={18}/>:<VolumeX size={18}/>}</button>
          <div className="ydok-v2-pop-anchor">
            <button className="ydok-v2-profile ydok-v2-glass" type="button" aria-expanded={profileOpen} onClick={()=>{setProfileOpen(v=>!v);setNotificationsOpen(false);}}><span className="ydok-v2-initials">{studentInitials}</span><span className="ydok-v2-profile-label"><b>{studentName}</b><small>{tr("Medical Student", "طالب طب")}</small></span><ChevronDown size={16}/></button>
            {profileOpen&&<div className="ydok-v2-popover ydok-v2-glass"><strong>{studentName}</strong><Link href="/dashboard">{tr("Open Dashboard", "الذهاب للوحة التحكم")}</Link><Link href="/dashboard/cases">{tr("Case Library", "مكتبة الحالات")}</Link></div>}
          </div>
        </div>
      </header>

      <nav className={`ydok-v2-rail ydok-v2-glass ${toolsOpen?"is-expanded":""}`} aria-label={tr("Simulation tools", "أدوات المحاكاة")}>
        <button type="button" className="ydok-v2-rail-control" aria-expanded={toolsOpen} onClick={()=>setToolsOpen(v=>!v)} title={tr("Expand tools", "توسيع الأدوات")}><Menu size={22}/>{toolsOpen&&<span>{tr("Clinical Tools", "الأدوات الإكلينيكية")}</span>}</button>
        <div className="ydok-v2-rail-sep"/>
        <button type="button" className={`ydok-v2-rail-control ${patientOpen?"is-active":""}`} aria-pressed={patientOpen} title={tr("Patient Information", "معلومات المريض")} onClick={()=>setPatientOpen(v=>!v)}><UserRound size={22}/>{toolsOpen&&<span>{tr("Patient Information", "معلومات المريض")}</span>}</button>
        <button type="button" className="ydok-v2-rail-control" onClick={openPatientChat} title={tr("Chat History", "سجل المحادثة")}><MessageCircle size={22}/>{toolsOpen&&<span>{tr("Chat History", "سجل المحادثة")}</span>}</button>
        <div className="ydok-v2-rail-sep"/>
        {tools.filter(t=>t.id!=="vitals").map(({id,label,Icon})=><button type="button" key={id} disabled={!liveSession} className={`ydok-v2-rail-control ${toolPanelOpen&&selectedTool===id?"is-active":""}`} title={label} onClick={()=>{setSelectedTool(id);setToolPanelOpen(true);setPatientOpen(false);setVitalsOpen(false);}}><Icon size={21}/>{toolsOpen&&<span>{label}</span>}</button>)}
        <button type="button" className={`ydok-v2-rail-control ${vitalsOpen?"is-active":""}`} title={tr("Vital Signs", "العلامات الحيوية")} aria-pressed={vitalsOpen} onClick={()=>setVitalsOpen(v=>!v)}><HeartPulse size={22}/>{toolsOpen&&<span>{tr("Vital Signs", "العلامات الحيوية")}</span>}</button>
        <div className="ydok-v2-rail-sep"/>
        <Link className="ydok-v2-rail-control" href={`/dashboard/cases?mode=${mode}`} title={tr("Case Library", "مكتبة الحالات")}><LayoutDashboard size={21}/>{toolsOpen&&<span>{tr("Case Library", "مكتبة الحالات")}</span>}</Link>
      </nav>

      {patientOpen&&<section className="ydok-v2-info ydok-v2-glass" aria-label={tr("Patient Information", "معلومات المريض")}>
        <header><span><UserRound size={20}/>{tr("Patient Information", "معلومات المريض")}</span><button type="button" title={tr("Close", "إغلاق")} aria-label="Close patient panel" onClick={()=>setPatientOpen(false)}><X size={18}/></button></header>
        {patientInfoError&&<p className="ydok-v2-message" role="alert">{patientInfoError}</p>}
        {!patientInfo&&!patientInfoError&&<p className="ydok-v2-message">{tr("Loading patient details...", "جار تحميل بيانات المريض...")}</p>}
        {patientInfo&&<>
          <div className="ydok-v2-patient-name"><span className="ydok-v2-person-icon"><UserRound size={24}/></span><div><strong dir="auto">{patientInfo.display_name||tr("Name not provided", "لم يتم تسجيل الاسم")}</strong><small>{caseCode}</small></div></div>
          <div className="ydok-v2-patient-row"><CalendarDays size={17}/><span>{tr("Age", "العمر")}</span><b>{patientInfo.age
    ? tr(
        `${patientInfo.age.precision === "approximate" ? "Approximately " : ""}${patientInfo.age.value} ${patientInfo.age.value === 1 ? patientInfo.age.unit.slice(0, -1) : patientInfo.age.unit}`,
        `${patientInfo.age.precision === "approximate" ? "حوالي " : ""}${patientInfo.age.value} ${({
          hours: "ساعة",
          days: "يوم",
          weeks: "أسبوع",
          months: "شهر",
          years: "سنة",
        })[patientInfo.age.unit]}`
      )
    : patientInfo.age_months===null?"—":patientInfo.age_months>=24?tr(`${Math.floor(patientInfo.age_months/12)} years`,`${Math.floor(patientInfo.age_months/12)} سنوات`):tr(`${patientInfo.age_months} months`,`${patientInfo.age_months} شهر`)}</b></div>
          <div className="ydok-v2-patient-row"><UserRound size={17}/><span>{tr("Sex", "النوع")}</span><b>{patientInfo.sex||"—"}</b></div>
          <div className="ydok-v2-patient-row"><UserRound size={17}/><span>{tr("Respondent", "المُجيب")}</span><b>{patientInfo.respondent_role||"—"}</b></div>
          <div className="ydok-v2-complaint"><ClipboardList size={18}/><b>{tr("Presenting Brief", "ملخص الحالة")}</b><p dir="auto">{patientInfo.short_brief||tr("Not provided", "غير متاح")}</p></div>
        </>}
      </section>}

      {vitalsOpen&&<section className="ydok-v2-vitals ydok-v2-glass" aria-label={tr("Vital Signs", "العلامات الحيوية")}>
        <header><span><Activity size={21}/>{tr("Vital Signs", "العلامات الحيوية")}</span><div><button title="Close" aria-label="Close vital signs" type="button" onClick={()=>setVitalsOpen(false)}><X size={18}/></button></div></header>
        <div className="ydok-v2-vital-grid">{vitalReadings.map(({name,short,recorded,unit,Icon})=><div className="ydok-v2-vital" key={short} title={name}><span><Icon size={17}/>{short}</span><strong>{recorded?.value??"—"}</strong><small>{recorded?.unit||unit}</small></div>)}</div>
        {baselineVitalsError&&<p className="ydok-v2-vital-note" role="alert">{tr("Vitals are temporarily unavailable.", "تعذّر تحميل العلامات الحيوية حاليًا.")}</p>}
        {!baselineVitalsError && vitalReadings.every((v) => !v.recorded)&&<p className="ydok-v2-vital-note">{tr("No baseline values were documented for this case.", "لا توجد قياسات مسجلة في بيانات الحالة.")}</p>}
      </section>}

      {!chatOpen&&!voicePanelOpen&&(patientChat.sending||latestPatientReply||replyTyping)&&<div className="f04v08-scene-reply ydok-v2-chat-bubble" aria-live="off"><div className="f04v08-reply-heading"><MessageCircle size={15}/>{patientChat.sending?tr("YA-DOK is thinking...", "يادوك بيفكر..."):replyTyping?tr("Patient is replying...", "المريض بيرد..."):tr("Patient", "المريض")}{(patientChat.sending||replyTyping)&&<span className="ydok-v3-typing-dots" aria-hidden="true"><i/><i/><i/></span>}</div><p dir="auto">{patientChat.sending?tr("Preparing a response...", "بيجهز الرد..."):replyShown}{replyTyping&&<span className="ydok-v3-caret" aria-hidden="true"/>}</p></div>}
      {!chatOpen&&!voicePanelOpen&&patientChat.error&&<div className="f04v08-scene-error" role="alert">{patientChat.error}<button onClick={()=>void patientChat.retryRefresh()}>{tr("Retry", "إعادة المحاولة")}</button></div>}

      <div className="ydok-v2-case-id ydok-v2-glass"><ClipboardList size={17}/>{caseCode||"—"}</div>
      <footer className="ydok-v2-dock ydok-v2-glass">
        {voicePanelOpen && <section id="point06-voice-panel" className="point06-voice-panel" dir={language === "ar" ? "rtl" : "ltr"} aria-label={tr("Voice conversation", "محادثة صوتية")}>
          <header className="point06-voice-head"><div><small>YA-DOK / VOICE</small><strong>{tr("Live conversation", "محادثة صوتية")}</strong></div><button type="button" className="point06-voice-close" onClick={closeVoice} aria-label={tr("Close voice and stop microphone", "إغلاق الصوت والميكروفون")}><X size={20}/></button></header>
          <div className="point06-voice-status" role="status" data-phase={voiceState.phase}>
            <span className="point06-voice-indicator" aria-hidden="true"/>
            {{idle:voiceTabPaused?tr("Paused — tab changed", "متوقف مؤقتًا بسبب تغيير التبويب"):tr("Ready to start", "جاهز للبدء"), listening:tr("Listening…", "في انتظار كلامك…"), "student-speaking":tr("Listening to your question…", "بيسمع سؤالك…"), transcribing:tr("Transcribing…", "بيحوّل الكلام لنص…"), review:tr("Review your question", "راجع سؤالك"), fallback:tr("Live transcription disconnected", "اتقطع الاتصال أثناء التسجيل"), thinking:tr("YA-DOK is thinking…", "يادوك بيفكر…"), generating:tr("Preparing patient audio…", "بيجهز صوت المريض…"), "patient-speaking":tr("Patient speaking…", "المريض بيتكلم…"), error:tr("Voice stopped", "المحادثة الصوتية توقفت")}[voiceState.phase]}
          </div>
          {voiceState.phase === "patient-speaking" && <button type="button" className="point06-voice-primary point06-voice-interrupt" onClick={()=>voiceRef.current?.interrupt()}><Mic size={19}/>{tr("Interrupt & speak", "قاطع الرد واتكلم")}</button>}
          {!voiceActive && <>
            <label className="point06-voice-check"><input type="checkbox" checked={voiceConsent} onChange={e=>setVoiceConsent(e.target.checked)}/><span>{tr("I agree to send simulated speech and replies to ElevenLabs. No real patient data.", "أوافق على إرسال الصوت والردود المحاكية إلى ElevenLabs، بدون بيانات مرضى حقيقية.")}</span></label>
            <label>{tr("Speech recognition", "التعرّف على الكلام")} <select value={recognition} onChange={e=>setRecognition(e.target.value)}>
              <option value="batch">{tr("Medical transcription (default)", "التعرّف الطبي (الافتراضي)")}</option>
              <option value="realtime">{tr("Realtime", "لحظي")}</option>
              <option value="mixed">{tr("Realtime · mixed Arabic and English", "لحظي · عربي وإنجليزي")}</option>
            </select></label>
            <label className="point06-voice-check"><input type="checkbox" checked={manualReview} onChange={e=>setManualReview(e.target.checked)}/><span>{tr("Edit each question before sending", "راجع كل سؤال قبل الإرسال")}</span></label>
            {process.env.NODE_ENV === "development" && <label className="point06-voice-check"><input id="point06-diagnostics-opt-in" type="checkbox" checked={diagnosticsEnabled} onChange={e=>{
              diagnosticConsent.current = e.target.checked;
              setDiagnosticsEnabled(e.target.checked);
              if (!e.target.checked) setVoiceTrace([]);
            }}/><span>{tr("Show transcript diagnostics for my authorized test speech in this tab", "اعرض تتبّع النص في التبويب ده لكلام الاختبار اللي بسمح بعرضه")}</span></label>}
            <p className="point06-voice-note">{tr("Use headphones for best results. Only simulated case questions.", "يفضل استخدام سماعات. اسأل عن الحالة المحاكية فقط.")}</p>
            {voiceTabPaused && <p className="point06-voice-note">{tr("Microphone off while away. Resume when ready; no question is automatically resent.", "الميكروفون اتقفل أثناء غيابك. استأنف لما تكون جاهز؛ مفيش سؤال هيتبعت تاني تلقائيًا.")}</p>}
            {patientChat.draft.trim() && <div className="point06-voice-recovery">
              <label htmlFor="point06-recovery-draft">{tr("Pending question", "سؤال معلق")}</label>
              <textarea id="point06-recovery-draft" dir="auto" rows={2} maxLength={1000} value={patientChat.draft} disabled={patientChat.sending} onChange={e=>patientChat.setDraft(e.target.value)}/>
              <p className="point06-voice-note">{tr("A failed request may already be saved. Check history if unsure. Retry the unchanged text to reuse its message ID.", "ممكن يكون الطلب اتحفظ رغم الخطأ. راجع السجل لو مش متأكد. أعد إرسال نفس النص لاستخدام نفس معرّف الرسالة.")}</p>
              <div className="point06-voice-actions"><button type="button" disabled={patientChat.sending||!canChat} onClick={()=>{closeVoice();void sendPatientQuestion();}}>{tr("Send as text", "إرسال كنص")}</button><button type="button" disabled={patientChat.sending} onClick={()=>{voiceRef.current?.stop();patientChat.setDraft("");patientChat.dismissSendError();}}>{tr("Discard draft", "تجاهل السؤال")}</button></div>
            </div>}
            {patientChat.error && <p className="point06-voice-error" role="alert">{patientChat.error}</p>}
            <button type="button" className="point06-voice-primary" disabled={!voiceConsent||!canStartVoice} onClick={startVoice}><Mic size={17}/>{voiceTabPaused||voiceState.phase==="error"?tr("Resume voice", "استئناف الصوت"):tr("Start conversation", "ابدأ المحادثة")}</button>
          </>}
          {voiceState.phase === "student-speaking" && voiceState.transcript && <p className="point06-voice-question" dir="auto">{voiceState.transcript}</p>}
          {voiceState.phase === "fallback" && <>
            <p className="point06-voice-note">{tr("Some audio was already sent. Use the saved recording for a separate transcription request?", "جزء من الصوت اتبعت. تحب تستخدم التسجيل المحفوظ في طلب تحويل جديد؟")}</p>
            <div className="point06-voice-actions"><button type="button" onClick={()=>voiceRef.current?.useRecording()}>{tr("Transcribe recording", "حوّل التسجيل لنص")}</button><button type="button" onClick={()=>voiceRef.current?.discard()}>{tr("Discard", "تجاهل")}</button></div>
          </>}
          {voiceState.phase === "review" && <><label className="point06-voice-note" htmlFor="point06-transcript">{tr("Recognized question (editable)", "السؤال بعد التعرف عليه (قابل للتعديل)")}</label><textarea id="point06-transcript" dir="auto" autoCorrect="off" autoCapitalize="none" spellCheck={false} rows={3} maxLength={1000} value={voiceState.transcript} onChange={e=>voiceRef.current?.edit(e.target.value)}/><div className="point06-voice-actions"><button type="button" className="point06-voice-primary" disabled={!voiceState.transcript.trim()||!canVoice||patientChat.sending} onClick={()=>void voiceRef.current?.confirm()}>{tr("Confirm & send", "تأكيد وإرسال")}</button><button type="button" onClick={()=>voiceRef.current?.discard()}>{tr("Discard", "تجاهل")}</button></div></>}
          {voiceState.phase === "thinking" && <p className="point06-voice-question" dir="auto">{voiceState.transcript}</p>}
          {latestPatientReply && voiceState.phase !== "thinking" && <div className="point06-voice-reply"><small>{tr("Latest saved reply", "آخر رد محفوظ")}</small><p dir="auto">{latestPatientReply}</p></div>}
          {voiceState.error && <p className="point06-voice-error" role="alert">{voiceState.error}</p>}
          {process.env.NODE_ENV === "development" && diagnosticsEnabled && voiceTrace.length > 0 && <details id="point06-transcript-diagnostics">
            <summary>{tr("Transcript diagnostics", "تتبّع النص")}</summary>
            {voiceTrace.map(row=><dl key={row.id}><dt>Turn</dt><dd>{row.id}</dd>{Object.entries(row.fields).map(([field,value])=><div key={field}><dt>{field}</dt><dd dir="auto">{value}</dd></div>)}</dl>)}
          </details>}
          {voiceActive && <div className="point06-voice-actions"><button type="button" onClick={()=>voiceRef.current?.stop()}>{tr("Stop voice", "إيقاف الصوت")}</button></div>}
          <small className="point06-voice-note">{tr("Local development · Half-duplex voice", "نسخة تطوير محلية · محادثة بالتناوب")}</small>
        </section>}
        <button type="button" className="ydok-v2-dock-btn" onClick={()=>{closeVoice();void runAction(paused?"resume":"pause");}} disabled={!liveSession||busy||ended||mode==="test"} title={mode==="test"?tr("Cannot pause an assessment", "لا يمكن إيقاف وقت الاختبار"):undefined}>{paused?<Play size={19}/>:<Pause size={19}/>}<span>{paused?tr("Resume", "استئناف"):tr("Pause", "إيقاف مؤقت")}</span></button>
        <button type="button" className="ydok-v2-dock-btn" onClick={openPatientChat}><MessageCircle size={20}/><span>{tr("Chat History", "سجل المحادثة")}</span></button>
        <form className="ydok-v2-chat-form" onSubmit={event=>{event.preventDefault();void sendPatientQuestion();}}>
          <button type="button" className={`ydok-v2-mic ${voiceActive?"is-recording":""}`} title={voiceState.phase==="patient-speaking"?tr("Interrupt & speak", "قاطع الرد واتكلم"):tr("Voice conversation", "محادثة صوتية")} aria-label={voiceState.phase==="patient-speaking"?tr("Interrupt & speak", "قاطع الرد واتكلم"):tr("Voice conversation", "محادثة صوتية")} aria-expanded={voicePanelOpen} aria-controls="point06-voice-panel" disabled={!voicePanelOpen&&(!canVoice||patientChat.sending||patientChat.loading)} onClick={toggleVoice}><Mic size={23}/></button>
          <input aria-label={tr("Your question to the patient", "سؤالك للمريض")} dir="auto" placeholder={tr("Type or speak to your patient...", "اكتب أو اتكلم مع المريض...")} value={patientChat.draft} onChange={event=>patientChat.setDraft(event.target.value)} maxLength={1000} disabled={!canChat||patientChat.sending||voiceActive} autoComplete="off"/>
          <button type="submit" className="ydok-v2-send" aria-label={tr("Send message", "إرسال")} disabled={!canChat||patientChat.sending||voiceActive||!patientChat.draft.trim()}>{patientChat.sending?<span className="f04v08-spinner"/>:<Send size={19}/>}</button>
        </form>
        <span className="ydok-v2-dock-sep"/>
        <button type="button" className="ydok-v2-end" disabled={!liveSession||busy||paused||ended} onClick={()=>{closeVoice();setConfirmEnd(true);}}><span>☎</span>{tr("End Session", "إنهاء الجلسة")}</button>
      </footer>

      {liveError&&<div className={styles.toast} role="alert">{liveError}</div>}
      {toolPanelOpen && (
        <div className={`${styles.overlay} ydokpreview_f05Overlay`} onClick={() => setToolPanelOpen(false)}>
          <aside className={`${styles.drawer} ydokpreview_f05Drawer`} onClick={(event) => event.stopPropagation()} aria-label="Clinical workspace">
            <div className={`${styles.drawerHeader} ydokpreview_f05Header`}>
              <div><small>CLINICAL WORKSPACE</small><h2>{tr("Diagnostic Tools", "الأدوات التشخيصية")}</h2><p>{tr("Request a finding to reveal the case-defined result.", "اطلب الفحص لعرض النتائج المعتمدة للحالة.")}</p></div>
              <button className={styles.iconButton} onClick={() => setToolPanelOpen(false)} aria-label="Close tools"><X /></button>
            </div>
            <div className={`${styles.toolList} ydokpreview_f05Tabs`}>
              {tools.map(({ id, label, Icon }) => (
                <button
                  key={id}
                  className={`${styles.toolChoice} ${selectedTool === id ? styles.toolSelected : ""}`}
                  aria-pressed={selectedTool === id}
                  type="button"
                  onClick={() => setSelectedTool(id)}
                >
                  <Icon size={19} /> {label} <ChevronRight size={15} />
                </button>
              ))}
            </div>
            <div className={`${styles.drawerDetail} ydokpreview_f05Detail`}>
              <div className="ydokpreview_f05SectionHeading">
                <div className="ydokpreview_f05SectionIcon"><activeTool.Icon size={24}/></div>
                <div className="ydokpreview_f05SectionName"><h3>{activeTool.label}</h3><p>{tr("Case-linked tools and saved results", "الفحوصات والنتائج المسجلة للحالة")}</p></div>
              </div>
              {liveSession && <F05ClinicalWorkspace
                session={liveSession}
                section={selectedTool}
                busy={busy}
                runAction={(action, body) => runAction(action, body)}
              />}
            </div>
          </aside>
        </div>
      )}

      {chatOpen && (
        <div className={styles.overlay} onClick={() => setChatOpen(false)}>
          <aside className={`${styles.drawer} ${styles.chatDrawer}`} onClick={(event) => event.stopPropagation()}>
            <div className={styles.drawerHeader}>
              <div><small>LIVE PATIENT</small><h2>{tr("Chat History", "سجل المحادثة")}</h2></div>
              <button className={styles.iconButton} aria-label="Close chat" onClick={() => setChatOpen(false)}><X /></button>
            </div>
            <div className={styles.transcript} aria-live="polite" aria-label="Saved patient conversation">
              {patientChat.loading && <p role="status">Loading saved messages...</p>}
              {!patientChat.loading && displayMessages.length === 0 && (
                <p>No messages yet. Introduce yourself to the patient.</p>
              )}
              {displayMessages.map((message) => (
                <div key={message.id} className={`${styles.message} ${message.role === "student" ? styles.studentMessage : ""}`}>
                  <small>{message.role === "student" ? "You · Student" : "Patient"} · {message.time}</small>
                  <p dir="auto" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{message.role === "patient" && message.id === lastPatientIndex && animatedReply ? replyShown : message.text}{message.role === "patient" && message.id === lastPatientIndex && replyTyping && <span className="ydok-v3-caret" aria-hidden="true"/>}</p>
                  {message.role === "patient" && cachedClip(message.id) && <button type="button" className="point06-replay-button" disabled={!canReplay} onClick={()=>void replayPatient(message.id)} aria-label={replaying === replayKey(message.id) ? tr("Stop replay", "إيقاف إعادة الاستماع") : tr("Replay patient reply", "إعادة سماع الرد")}><Volume2 size={15}/>{replaying === replayKey(message.id) ? tr("Stop", "إيقاف") : tr("Replay", "اسمع تاني")}</button>}
                </div>
              ))}
              {replayError && <p role="alert" className="point06-voice-error">{replayError}</p>}
              <div ref={chatTailRef} />
            </div>
            {patientChat.error && (
              <div role="alert" style={{ color: "#ffd6c6", background: "#642c29", padding: 10, borderRadius: 10, marginBottom: 9, fontSize: 12 }}>
                {patientChat.error}
                <button type="button" onClick={() => void patientChat.retryRefresh()}
                  style={{ display: "block", marginTop: 7, color: "white", textDecoration: "underline" }}>
                  Refresh history
                </button>
              </div>
            )}
            {!canChat && (
              <p style={{ color: "#edd0aa", fontSize: 12, marginBottom: 8 }}>
                {!liveSession ? "Connecting to your simulation..." : ended ? "Session completed · chat is read-only." : paused ? "Resume the session to chat." : "Finish the current action first."}
              </p>
            )}
            <p className="f04v08-history-note">المحادثة محفوظة تلقائيًا. اكتب سؤالك من الشريط السفلي في العيادة.</p>
          </aside>
        </div>
      )}

      {confirmEnd && (
        <div className={styles.modalOverlay}>
          <div className={`${styles.glass} ${styles.modal}`} role="dialog" aria-modal="true" aria-labelledby="end-title">
            <h2 id="end-title">{tr("Complete this session?", "هل تريد إنهاء الجلسة؟")}</h2>
            <p>
              {tr("You can finish at any point. Submit your diagnosis; skipped clinical steps will remain recorded as not performed. Treatment is optional.", "يمكنك إنهاء الجلسة الآن بعد إدخال التشخيص. الخطوات التي لم تُجرَ ستبقى مسجلة، وخطة العلاج اختيارية.")}
            </p>
            {!liveSession?.diagnosis && (
              <div style={{ display: "grid", gap: 10, marginTop: 16 }}>
                <textarea
                  aria-label="Diagnosis"
                  placeholder="Your diagnosis"
                  value={diagnosisText}
                  onChange={(e) => setDiagnosisText(e.target.value)}
                  style={{ padding: 12, background: "#18342d", color: "white", borderRadius: 10 }}
                />
                <textarea
                  aria-label="Treatment plan (optional)"
                  placeholder="Treatment plan (optional)"
                  value={planText}
                  onChange={(e) => setPlanText(e.target.value)}
                  style={{ padding: 12, background: "#18342d", color: "white", borderRadius: 10 }}
                />
              </div>
            )}
            <div className={styles.modalActions}>
              <button className={styles.dockButton} onClick={() => setConfirmEnd(false)}>{tr("Cancel", "إلغاء")}</button>
              <button
              className={styles.endButton}
              disabled={!liveSession || busy || paused || ended}
              onClick={() => {
                void finish(diagnosisText, planText).then((done) => {
                  if (done) setConfirmEnd(false);
                });
              }}
            >
              {busy ? tr("Saving...", "جار الحفظ...") : tr("Submit & Complete", "حفظ وإنهاء") }
            </button>
            </div>
          </div>
        </div>
      )}

      {ended && (
        <div className={styles.modalOverlay}>
          <div
            className={`${styles.glass} ${styles.modal}`}
            role="status"
            style={{ width: "min(860px, 96vw)", maxHeight: "90vh", overflowY: "auto" }}
          >
            <CheckCircle2 size={36} className={styles.successIcon} />
            <h2>{tr("Session completed", "انتهت الجلسة")}</h2>
            <p>{tr("This simulation session was completed and saved.", "تم إنهاء الجلسة وحفظها بنجاح.")}</p>
            {liveSession && <F05ClinicalReview sessionId={liveSession.session_id} />}
            {liveSession && <AIEvaluatorReport sessionId={liveSession.session_id} language={language} />}
            <div className={styles.modalActions}>
              <a className={styles.dockButton} href="/dashboard">Dashboard</a>
              <button className={styles.endButton} onClick={resetPreview}>{tr("Try Again", "محاولة جديدة")}</button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
}
