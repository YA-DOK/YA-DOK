# Point 06 completion report

2 December 2026 · Local development branch `feature/point06-voice-conversation`

**Delivery configuration.** Train and Test now default to the researched `scribe_v2_medical` batch configuration. After microphone consent, completed transcriptions submit automatically in either mode. Pre-send editing and realtime recognition are optional. Failed or empty results stop the turn. Capped recordings and explicitly inaudible segments remain editable. Yasmine plays at pitch-preserving **0.90×**. The sections below record earlier configurations and measurements. This closure used no paid calls and supplies no new recognition or listening score.

## Human acceptance follow-up · 2 December 2026

### Transcript integrity and recognition

The reported text was **«يا عمها كم سنة؟»**. The original microphone audio, provider events and selected mode for that human turn are unavailable. The checkout showed no STT-side LLM call, substitution table or request for provider transcript editing. Scribe can misrecognize an utterance directly. The incident evidence cannot distinguish acoustic misrecognition from an explicit edit during manual review or establish what the microphone captured.

1. The browser requests mono capture, echo cancellation, noise suppression and automatic gain control. The worklet groups incoming samples into 20 ms frames at the actual AudioContext rate. Local VAD keeps up to 300 ms of pre-roll, triggers after 60 ms above the start threshold, releases buffered frames after 180 ms of voiced activity, and ends after 800 ms of quiet or the 12-second limit. The browser requests a 16 kHz context and otherwise resamples supported native rates to 16 kHz mono signed little-endian PCM.
2. Scribe receives 100 ms chunks plus one manual final commit containing the remaining 20–100 ms. Realtime already received the complete VAD tail. Previously the fallback WAV discarded 600 ms below the energy threshold, which could include soft consonants. Fallback now retains the same tail. Offline tests compare PCM ordering at every final chunk size and preserve a low-level final frame in both paths.
3. The normal socket requests `scribe_v2_realtime`, with Arabic as primary and English as secondary. Previously both were unspecified. The opt-in mixed mode keeps the previously exercised `scribe_v3_live`, automatic multilingual decoding and five vocabulary hints (`dry`, `بلغم`, `كحة`, `fever`, `حرارة`). These bias recognition at the provider. The application never inserts them into a transcript. Batch uses `scribe_v2_medical` with automatic language detection. Both transports explicitly request `no_verbatim=false`. Neither includes `transcript_edit`. Realtime ignores separate edited-text events and stops before sending audio if the handshake explicitly reports editing or disfluency removal. The browser and socket regressions inspect the actual outgoing parameters against loopback substitutes. There was no new paid handshake. [Realtime protocol](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime) · [Language options](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/language-options)
4. An interim partial can update the screen. Only Scribe's committed `text`, or a student's explicit edit, can enter the idempotent message POST. Outer whitespace is trimmed. Spelling, internal spaces, disfluencies, script, numbers and punctuation are preserved. The review textarea disables browser autocorrect, capitalization and spellcheck. Risk comparisons and F04 routing normalize private working copies. F04 strips directional controls from the model-facing copy for security. The repository saves the original trimmed question from the reservation into the student message and event. A disposable PostgreSQL regression submitted a synthetic disfluent version of the reported wording, retried its ID and read back one identical student message.

### Train and Test confirmation

The confirmed UX defect was the positive list of four questions plus exact agreement between the latest partial and the final. Mixed mode also disabled the Train auto-send control. Train can now send ordinary realtime commits in either recognition mode when the student opts in. Missing or revised partials alone do not block it. Explicit inaudibility, unfinished alternatives, certain isolated fragments, or loss of a recognized negation or medical English term can trigger review. These checks do not estimate provider confidence. Manual Train, Test, capped captures and every batch result still require confirmation. Empty or unacknowledged finals cannot submit a question. The paid synthetic benchmark fixture separately requires its reference before confirming.

### Inspecting a development test

Before starting voice, select **Show transcript diagnostics for my authorized test speech in this tab**. After the turn, expand **Transcript diagnostics**. Compare the microphone settings, requested Scribe settings and provider-reported handshake, latest provider partial, raw committed text, optional edit, submitted question and saved message ID. A fallback shows the batch model reported by the backend and the draft. Open Chat History after the turn to see the saved question. Fields the provider omits are labeled accordingly. The panel keeps at most two turns in memory. Clearing the checkbox, changing sessions or reloading clears the trace. Audio, credentials and raw provider objects are excluded. Normal timing logs remain text-free.

### Egyptian speech and playback

Streaming, buffered playback and replay share pitch-preserving 0.90× playback. The [offline listening sheet](point06-listening/index.html) uses the same speed. Yasmine, Luna, the validated F04 fast paths and the committed-reply requirement remain in place. Contextual speech rendering distinguishes breathing from desire, a chest observation from a blood draw, and a mother's uncertainty from an affirmative answer. For example, **سحب خفيف تحت الضلوع مع كل نفس** receives **سَحْب خفيف تحت الضُّلوع مع كل نَفَس**. A measured whole temperature followed by **وبتنزل شوية** can receive spoken numbers and a clause pause. Decimals retain their precision. These transformations affect the synthesis input only. Pure Egyptian greetings now have a shorter response, and the Luna prompt discourages formal thank-you formulas while retaining the respondent's personality, evidence and uncertainty.

For the next authorized human test, compare a short Egyptian age question and a mixed cough question against the actual spoken words before checking the saved questions. Listen for breathing, rib retraction, numbers, units and uncertainty at 0.90×, then replay once. The retained age clip can check the new speed offline. It predates the rendering changes. Current recognition accuracy, pronunciation, naturalness, and live latency have no new human or paid measurement.

### Follow-up verification

The full backend suite passed **513 tests in 26.73 s** with four existing warnings. TypeScript passed. All **66 frontend checks** passed across capture/VAD (13), conversation (18), realtime and transcript handling (28), and streaming/replay (7). A separate Chromium worklet test used a synthetic microphone and loopback services, sent 24 nonfinal chunks and one commit, and started playback before EOF. The signed-in React fixture verified the opt-in diagnostics, one batch upload, one message POST, one speech request, and native playback and replay both at 0.90× with pitch preservation. These checks used local fixtures and generated no new Yasmine speech. The later human review is the acceptance test for the sound.

## Final targeted pass · 2 December 2026

### Why the two peak-temperature turns stopped

| Previous attempt | What the evidence establishes | Why no question was saved |
| --- | --- | --- |
| 3 · Realtime | Scribe committed after 1,176 ms from estimated end of speech. A partial was observed. All three expected concepts matched, but the normalized final differed from the fixture's **«الحرارة وصلت كام»**. That rules out the one temperature wording allowed for automatic submission. The trace cannot establish which words differed or whether the last partial also disagreed with the final. | The controller offered the transcript for editing. The test fixture confirms only an exact normalized reference and ended the attempt. No F04 or TTS request followed. |
| 6 · Batch fallback | One batch request returned after 3,798 ms from estimated end of speech. All four expected concepts matched, but the normalized reference differed. Every batch result in the preview requires review, even when its wording is exact. | The fixture again declined to confirm the difference. An explicit student confirmation can proceed from this state. There was no second upload, F04 submission or synthesis. |

Both holds were intended. The diagnostic gap was that the trace recorded the review state without its reason. The controller now records timing markers for a batch result, capture limit, unapproved wording, absent partial, or partial/final disagreement as applicable. The benchmark separately identifies a fixture reference mismatch. These diagnostics contain no transcript or audio. Offline tests exercised representative wording changes, an absent partial, a perfect batch transcript, editing, and repeated confirmation. The auto-send eligibility list is unchanged. A concept match alone cannot authorize a message.

### F04 routing on the existing questions

The archived file was `yadok_f04_benchmark_20261202_120115_206533.json`. We evaluated its 20 distinct Luna questions locally against the hash-pinned approved `SYN-PED-RESP-001` projection. All four candidates passed the ordinary production response validator with the literal question and matched the accepted Luna intent, answerability and full set of fact IDs.

| Question | Deterministic property | Approved evidence IDs |
| --- | --- | --- |
| Q03 · added | Fever duration, with agreement between onset and chief complaint | `chief_complaint__0`, `onset_duration__0` |
| Q04 · existing | Highest home temperature | `fever__0` |
| Q13 · added | Wet-diaper count in the exact requested time window | `urine_output__0` |
| Q15 · existing | Age in months | `demographic_age__0` |

The new rules read numeric values from affirmative, projected history. They support narrowly recognized source wording and counts of 3–10. Fever duration requires consistent timing in the relevant history. Wet diapers require one explicit maternal observation for a daughter and a matching hour window. Changed values and windows were tested with independent synthetic fixtures. Ambiguous wording, conflicting or missing evidence, unsupported counts, and compounds fall through. The other 16 archived questions retained their existing routes, including the combined temperature/duration question and the undocumented cough type. Ownership, version pinning, reservation, clinical validation, evidence, literal coverage, privacy checks, persistence and idempotency remain on the shared path. TTS still requires the committed reply. The 4/20 figure measures routing coverage on this case. It supplies no new live latency measurement.

### Recordings and human acceptance

Open the [offline listening sheet](point06-listening/index.html) in Chrome or Edge. It plays the original [Yasmine age calibration clip](point06-listening/age-calibration.mp3) at 0.90× with pitch preservation and accepts local MP3 files for the three checks. The copied calibration file matches the capture byte for byte, decodes in FFmpeg and Chrome, and is **31,390 bytes / 1.959 seconds** at source speed. Its SHA-256 is `f32df238083921e355ce6557ddcfbdde776c838b2b5622afe2890a467e6a705f`. Headless Chrome also played a local file selected through the sheet. The technical check used muted output.

| Requested Yasmine recording | Original to recover from the earlier ten-turn run | Native Egyptian listener check |
| --- | --- | --- |
| Open-history caregiver narration | Turn 5 or 8 | Listen for a concerned mother speaking conversationally, with natural clause breaks. Compare the observations and breathing vocabulary to the saved reply. |
| Temperature and duration | Prefer turn 6 or 9, which verified both values | Write down both values and units before opening the answer on the sheet. Check 39 °C and three days, Egyptian number pronunciation and the pause between them. |
| Uncertainty about cough type | Turn 10, whose transcript preserved both alternatives and whose reply was unknown | Listen for first-person uncertainty. The delivery must preserve uncertainty about dry versus productive cough without asserting either. |

**Audio recovery blocker.** All three categories were synthesized and replayed during the earlier run. Their MP3 bodies were held in a disposable browser session, and that run did not export them. Only age was saved in the later closure run. The workspace, related local artifacts and archived voice-research and blinded-evaluation packages yielded no verified originals for these three turns. The research samples have different voices or scripts. An ElevenLabs history lookup for existing Yasmine generations returned HTTP 401. No new synthesis was requested. An authorized holder can supply the earlier exports if retained. Until then the three formal listening checks are blocked.

**Minimal listening procedure.** One native Egyptian Arabic listener can use the sheet offline without a login. Set the volume using age, select an authenticated original for each row, listen once, then replay against the canonical reply. Record a pass or fail per row for pronunciation and units, phrasing and pauses, and caregiver affect. Record the troublesome word and timestamp for each failure. If only older exports are supplied, record their generation date and distinguish that assessment from acceptance of any later speech-rendering edits. The aim is one judgment per scenario. A fresh live capture would require separate approval.

```powershell
Start-Process 'C:\Users\ashra\Desktop\YA-DOK-Voice-Integration\docs\point06-listening\index.html'
```

### Verification and remaining blockers

- The complete backend suite passed **504 tests in 10.51 s**, with four existing warnings. It used a disposable local PostgreSQL cluster. Frontend TypeScript passed. All **56** offline frontend checks passed across conversation (18), realtime and review (19), VAD (12), and streaming/replay (7).
- **Performance remains open.** The prior age sample reached decoded audio in 2.243 s with immediate fixture confirmation. The reviewed peak turns produced no audio. Q03 and Q13 have offline validation only. A median for ordinary straightforward spoken questions, including human review when required, cannot be calculated from these results.
- **Speech acceptance remains open.** The three originals and native-listener judgments are outstanding. A previous positive short mixed-language recording and negative control support that synthetic example only. Generalization to human Arabic–English speech has no human sign-off.
- The earlier signed-in replay, interruption, microphone reacquisition, real STT and streaming acceptance results stand. This pass made no changes to Luna, Yasmine, the provider configurations, playback, or those integration paths. The exact app start commands and separately authorized three-prompt procedure appear under [Starting the development app](#starting-the-development-app) and [Three-prompt signed-in acceptance procedure](#three-prompt-signed-in-acceptance-procedure).

The targeted edits are in `backend/app/ai/f04/service.py`, `backend/tests/test_point06_closure.py`, `frontend/lib/voice/voice-conversation.ts`, `frontend/lib/voice/voice-timing.ts`, `frontend/tests/voice-realtime.test.cjs`, `frontend/tests/voice-live.mjs` and the report and listening files under `docs`.

## Closure pass · 2 December 2026

The six additional attempts used the same hash-pinned synthetic pediatric case and disposable nonproduction database. Charges were bounded by provider requests. The observed totals were **6/6 conversation attempts, 0/12 LLM calls, 1/6 TTS calls, 5/6 realtime STT sessions, and 1/2 batch STT calls**. These are request counts. Provider billing amounts were not retrieved.

| Attempt | Input and path | EOS to committed transcript | Observed result |
| ---: | --- | ---: | --- |
| 1 | Short cough question, v3 multilingual | 2,477 ms | Cough and phlegm recognized. “Dry” missed. Recognition-only comparison, zero sends. |
| 2 | Identical audio, v3 multilingual with five vocabulary terms | 1,226 ms | Normalized exact match, including Latin-script “dry” and Arabic phlegm. Zero sends. |
| 3 | Peak temperature, v2 realtime | 1,176 ms | All three scored concepts survived. The final text differed from the scripted reference. Held for review, zero sends. |
| 4 | Age in months, v2 realtime | 1,188 ms | Exact transcript confirmed by the fixture, one clinically validated reply, one synthesis. EOS to browser playing **2,222 ms**, EOS to decoded signal **2,243 ms**. |
| 5 | Phlegm-only negative control, application v3 vocabulary configuration | 2,045 ms | Exact match. The recognizer did not insert the prompted “dry”. Zero sends. |
| 6 | Peak temperature, forced pre-audio failure followed by real batch STT | 3,798 ms | One batch upload, zero socket sessions. All four scored concepts survived, but the reference differed. Held for review, zero sends. |

**What the 2.243 s includes.** The age turn included 800 ms of VAD silence, 388 ms from commit to transcript, 223 ms for F04 submission through committed reply, 718 ms from TTS request to the first browser byte and 113 ms from first byte to non-silent decoded audio, plus 1 ms between transcript and submission. F04’s local database read, reservation and commit took 4.63, 41.34 and 65.95 ms. The speak lookup took 3.20 ms. The server received the first nonempty provider audio chunk after 709.2 ms. The first decoded signal preceded EOF by 161 ms. The fixture confirmed an exact reference immediately, so the measurement excludes human review time. Chrome used muted output. There is one completed sample and no defensible live distribution for the fast path.

**F04 decision.** Re-reading the existing 40-row benchmark yielded 20/20 Luna acceptances, averaging 5.054 s across attempts. Flash Lite accepted 16/20, with four rejections and a previously identified overclaim, averaging 1.450 s across attempts. The fast path constructs a structured candidate for exact, self-contained Arabic age-in-months and peak-temperature questions. Age uses the projected demographic fact for a daughter aged 3–23 months. Peak temperature requires a unique matching explicit home-peak Celsius fact with an integral value. The reply identifies the setting without attributing the measurement to a particular person. Other formulations, compounds, conflicting matches and unsupported cases use Luna. Both routes use the existing ownership, reservation, evidence, numeric, literal coverage, hidden-answer screening, lease and persistence checks. Speech continues to use the committed reply lookup. Retry is limited to one connection establishment failure within the existing generation deadline. HTTP statuses and ambiguous read/write failures are not automatically retried. The normal same-ID retry and idempotent transaction remain authoritative.

**Mixed recognition decision.** The preview now offers an opt-in Arabic–English mode using the verified `scribe_v3_live` endpoint, multilingual mode and a fixed public vocabulary of five terms. It always opens an editable review. Scribe v2 remains the default. In Train, automatic sending is restricted to a small set of self-contained age and temperature formulations with agreement between the partial and final transcript. Batch fallback, clipping, unrecognized formulations and Test mode require review. That agreement is a conservative heuristic, not a provider confidence score or a guarantee against confidently wrong recognition. No missing term is filled in. The v3 finding is limited to one positive recording and one negative control. [ElevenLabs multilingual options](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/language-options) · [ElevenLabs keyterm prompting](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/batch/keyterm-prompting)

**Signed-in replay and interruption.** A fresh Next development instance served the actual React preview. A Supabase SDK password sign-in against a loopback test identity issuer established the synthetic student session. The browser loaded the session, reviewed the fallback transcript, submitted it, opened Chat History and clicked Replay. Native audio playback started twice with one batch upload, one message POST and one speech request. This UI test reused the actual age MP3 and used local API fixtures. The separate live age turn verified interruption, real worklet microphone reacquisition, the same-ID retry returning the identical saved reply, and replay without another provider request.

**Egyptian delivery.** Speech-only rules now distinguish breathing and uncertainty phrases and mark written-out Egyptian age and temperature expressions. The caregiver prompt uses a short clause break between a measurement and a separate observation. The identity, model, 0.80× pitch-preserving playback and canonical clinical text remain intact. The captured age MP3 is 1.96 s at source speed, with a measured peak of −5.3 dB and mean of −22.6 dB. Those measurements verify decodability and level. Pronunciation, conversational naturalness and emotional delivery still require the native-listener check below. The local recording can be reused without another synthesis. [Synthetic age reply](../backend/.pytest_cache/point06-closure-audio/age-2.mp3)

**Reproduction.** Run `node scripts/test-point06-react.cjs` from `frontend` for the offline signed-in replay regression. It uses the captured clip when present and generates an offline tone otherwise. The live runner’s six selections, in order, were `mixed --scribe-trial multilingual`, `mixed --scribe-trial keyterms`, `peak`, `age`, `wet_only --scribe-trial keyterms`, and `peak_batch`. The first two were comparisons using the same recorded stimulus. Peak and age shared one invocation with `--listening-dir .pytest_cache/point06-closure-audio`. No additional paid attempt is authorized under this pass.

### Closure regressions and coverage

- Offline replay of the original 20 distinct benchmark questions through the new eligibility and validation logic matched **2/20**. For Q04 (peak temperature) and Q15 (age in equivalent units), the grounded candidates passed literal coverage, numeric and leakage checks and matched the accepted Luna intent, answerability and evidence IDs. Their historical Luna times were 3.889 and 3.261 s. The other 18 questions remain on the existing paths. This was an offline routing check, not a new 40-turn latency measurement.
- The full backend suite passed **489 tests** with four existing warnings. TypeScript passed. All **52 frontend Node checks** passed (12 VAD, 18 conversation, 15 realtime, 7 stream/replay). The offline Chrome transport test observed 24 nonfinal chunks, one commit and one synthesis. The separate signed-in React test observed native replay and counted exactly one message and one speech request.
- Changes in this pass cover the F04 service and provider, speech-only normalization, the voice controller and realtime client, the existing simulation preview, the bounded live benchmark, and regression tests. The new files are `backend/tests/test_point06_closure.py` and `frontend/scripts/test-point06-react.cjs`.
- The remaining acceptance gaps are repeatable four-second performance across simple questions including real review time, generalization to human code-switched speech, and native-listener assessment of pronunciation, pauses and caregiver affect. The six attempts are exhausted.

## Earlier ten-turn benchmark

Ten approved paid turns produced nine validated Luna replies and nine Yasmine MP3 streams. Chrome rendered non-silent audio before download completion on all nine. The four-second latency target was missed on every completed turn. The longer mixed-language question passed recognition and clinical checks, but the short “dry” question failed twice. Human listening sign-off remains open.

## Paid live acceptance · 2 December 2026

**Isolation and budget.** The benchmark used only `SYN-PED-RESP-001`. Its local approved export passed publication validation, matched the archived approval digest, and reproduced the approved benchmark’s projected history facts. Each run pinned that payload by SHA-256 in a new password-protected loopback PostgreSQL cluster with a synthetic owner. The normal chat, token, batch and speak routes checked that owner and session. The identity service was a local fixture. Remote identity latency and a signed-in React page were outside this measurement. The microphone played Windows-synthesized Hoda and David audio through Chrome’s fake device. The application worklet, VAD, controller, provider socket, media decoder, transactional repository and HTTP providers were real. No human recordings or production database connections were used.

All **10/10 authorized conversation attempts** were used, including the failed first attempt. Outbound attempts comprised 9 token requests, 7 Scribe Realtime sessions with commits, 3 batch transcriptions, 10 Luna requests and 9 Yasmine streaming requests. There were zero coverage repairs. Prompt recordings were synthesized locally. Provider invoices were not queried.

### Per-turn measurements

All values are milliseconds. EOS is the VAD estimate of the end of speech. STT includes the 800 ms silence window. The “after commit/upload” column starts at WebSocket commit or batch upload. F04 runs from canonical submission through validated database commit and return to the browser. TTS first byte starts at the browser’s speech request. The final two columns both start at EOS.

| Turn | Synthetic prompt | STT path | STT | After commit/upload | F04 | TTS first byte | Chrome playing | Non-silent signal |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Open history | RT | 1412 | 611 | Failed | — | — | — |
| 2 | Temperature / duration | RT | 1133 | 333 | 6814 | 2291 | 10282 | 10374 |
| 3 | Short mixed cough | RT | 1180 | 379 | 7510 | 1095 | 9789 | 9850 |
| 4 | Temperature / forced fallback | Batch | 2588 | 1788 | 5079 | 1521 | 9504 | 9589 |
| 5 | Open history | Batch | 2312 | 1512 | 9595 | 613 | 12532 | 12601 |
| 6 | Temperature / duration | RT | 1828 | 1028 | 4098 | 462 | 6772 | 6861 |
| 7 | Short mixed cough + hints | RT | 1177 | 376 | 9399 | 374 | 11542 | 11631 |
| 8 | Open history / routing trial | RT | 1401 | 600 | 8667 | 756 | 10877 | 10952 |
| 9 | Temperature / routing trial | Batch | 2493 | 1693 | 4718 | 434 | 8194 | 8269 |
| 10 | Long mixed cough / routing trial | RT | 1197 | 396 | 5358 | 612 | 7194 | 7289 |

- Across nine completed turns, median EOS to Chrome `playing` was **9,789 ms**, and median EOS to first non-silent decoded output was **9,850 ms** (range **6,861–12,601 ms**). Among the seven completed temperature or cough questions, including fallback and recognition misses, the medians were **9,504 ms** and **9,589 ms**. Nine observations across different prompts and paths do not support a useful p95.
- Across seven realtime commits, median EOS to final transcript was **1,197 ms** and median commit to final was **396 ms**. Chrome sent 30–56 nonfinal PCM chunks per connection. Scribe produced a partial before estimated EOS on four of seven turns. A delayed partial could arrive during trailing silence or after commit. Each connection issued one commit.
- Across nine completed turns, F04 had a **6,814 ms** median and was the longest stage every time. Median local database time for session read, reservation/history and committed write together was **24.10 ms**. Median additional speech authorization and reply lookup was **2.76 ms**. For turns 8–10 respectively, session reads took 5.00 / 2.61 / 2.80 ms, reservations took 10.59 / 25.15 / 4.63 ms, commits took 14.80 / 10.93 / 9.72 ms and speak lookups took 4.57 / 2.19 / 2.17 ms. These figures exclude the later idempotency replay. For turn 1 the provider adapter failed after **2,598 ms** without an HTTP response or saved reply. That trace cannot identify its exact transport failure.
- TTS had a **613 ms** median to first browser byte. On turns 8–10 the separate server timer from synthesis entry through the first nonempty provider MP3 chunk measured **747 / 405 / 605 ms**. The original audio element, at **0.80×** with pitch preservation enabled, produced its first signal **388–3,728 ms before EOF** across all nine streams. An analyser sampled the element’s decoded output every 8 ms at an amplitude threshold of 0.002. This measures digital playback onset. Chrome’s output was muted, so physical speaker onset and perceived speech quality require a listener.

### Findings and changes

| Check | Evidence and decision |
| --- | --- |
| Egyptian Arabic | The expected concepts survived all seven Arabic-only inputs. The final two temperature checks verified both the case’s 39°C and three days in the saved reply. The normalized full-string check differed from the scripted reference on all ten turns. The concept checks are narrow and do not estimate population word error rate. |
| Arabic–English | The short **«الكحة dry ولا ببلغم؟»** retained the cough concept but lost both alternatives on turns 3 and 7. Arabic primary plus English secondary in the test socket gave no improvement. Turn 3 returned uncertainty. Turn 7 returned partial information for the misrecognized question and failed the intended unknown-only case. Turn 10, **«بالنسبة للكحة عندها، is it a dry cough، ولا فيها بلغم؟»**, used a longer English phrase with brief gaps at the synthesized speaker changes. Scribe preserved Arabic cough, Latin-script “dry” and phlegm, and F04 returned unknown with zero cited facts. The default recognizer still uses automatic language detection. Mixed-language users can review and edit a draft before submitting. [Scribe Realtime parameters](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime) |
| Replay and interruption | Nine complete MP3s replayed from the original in-memory bytes, with a fresh non-silent signal and zero extra synthesis calls. All nine interrupts paused the original element before capture resumed. On turns 8–10 the harness also reacquired the fake microphone through the real worklet before replay. The other six checked controller ordering at its capture callback. These runs exercised the media/controller path. The signed-in React replay button was not clicked in this benchmark. |
| Fallback and idempotency | Turn 4 deliberately failed initialization before audio submission and exercised one real batch upload. Turns 5 and 9 fell back naturally before any realtime audio was sent. On each completed turn the client retried the same message ID after the reply committed. The server returned identical saved reply text and request ID, with one Luna request and one TTS request per turn. Turn 1 produced no audio. |
| HTTP connections | On turns 2–4 every TTS request opened a fresh connection. TCP plus TLS took 493 / 495 / 804 ms. The application already pooled its clients, but the default five-second idle expiry elapsed during speech and F04. The voice/model pool now keeps at most 20 idle connections for 60 seconds, under its existing 40-connection limit. All six later TTS requests reused a connection. Median first browser byte fell from 1,521 ms in the first three successful turns to 537 ms in the next six. Prompt mix and network conditions also varied. |
| Token startup | Turn 5 recorded a TLS `ConnectTimeout` at 3,367 ms wall time under the original two-second connection-phase limit. Token issuance now allows up to four seconds for an HTTP phase under a 4.5-second total deadline, inside the existing five-second browser startup window. The final three token HTTP calls succeeded. Turn 9 still fell back before socket readiness despite HTTP headers arriving in 444 ms. The browser trace did not identify why. |
| Same-model routing | Turns 8–10 used a fixture-only `provider.sort="latency"` trial with the identical Luna model, strict schema, ZDR, denied data collection and required parameters. On the same history and temperature prompts the adapter took 8.610 / 4.674 s with sorting versus 9.541 / 4.067 s on turns 5–6 without it. The direction differed, and the sample is too small to attribute causality. Application routing stays at baseline. [OpenRouter routing](https://openrouter.ai/docs/guides/routing/provider-selection) |

### Minimum remaining listening check

One native Egyptian Arabic listener familiar with pediatric consultations can review three complete replies on the intended output device. Record a pass or the exact misheard word for each. Obtaining new paid replies requires renewed authorization.

1. **Open history.** Listen for a calm, concerned caregiver, natural clause boundaries and breathing/cough vocabulary appropriate to the saved text. Listen once more through Replay to check clarity and clipping.
2. **Temperature and duration.** Identify the temperature and elapsed days by ear before reading the transcript. Check the Egyptian pronunciation of the number and unit, 0.90× pace, and whether interrupt stops the voice cleanly.
3. **Unknown cough type.** Verify the draft preserves both “dry” and phlegm before submission. Listen for natural first-person uncertainty without suggesting either alternative as an established symptom. This also gives a human code-switch observation on the failing short prompt.

## Voice turn and privacy

1. The signed-in student opts in to simulated speech. After microphone permission, the existing AudioWorklet starts a single mono capture. Local VAD keeps pre-roll, waits for confirmed speech and emits 20 ms frames. The browser batches 100 ms of signed little-endian PCM16 at 16 kHz. Native-rate frames are integrated into 320 output samples. Silence, rejected noise and partial transcripts cannot submit a question.
2. An authenticated `POST /api/v1/simulation/sessions/{id}/voice/realtime-token` checks the development flag, consent, owner, published pinned version, pause, completion and assessment deadline. A session-row lock serializes six issuance attempts per rolling minute across workers. One bounded JSON record in the existing request table stores timestamps. The transaction closes before token issuance. The server uses its pooled HTTP client and returns a single-use Scribe token with `Cache-Control: no-store`. The browser receives no account key. The provider's unused-token lifetime is 15 minutes. Each redeemed token has a 45-second provider session cap. A granted provider token cannot be remotely revoked by this implementation.
3. The browser connects directly to Scribe v2 Realtime using manual commit and automatic language detection. Partials update the listening UI. One explicit commit after VAD stop can produce one final transcript. Startup and finalization have five-second client deadlines. Queued PCM is capped at two seconds, and excess socket backpressure ends the stream. Stop, pause, mute, end, hide, page exit and interruption cancel the appropriate capture or playback scope.
4. If initialization fails before any audio is sent, the original bounded WAV goes through the existing batch STT route once. If a connection drops after audio was streamed but before commit, the student can discard the recording or explicitly request separate batch transcription and review its result. A lost acknowledgement after commit, an empty final, or `insufficient_audio_activity` stops the turn. A batch 422 distinguishes empty input, empty recognition, length and provider input rejection. None automatically resubmits. The provider can bill audio received before disconnect.
5. Train auto-send requires the existing opt-in and an unclipped turn. Test mode, manual Train mode, clipped recordings and manually recovered recordings require review. F04 uses the canonical idempotent chat POST. Only an accepted, saved reply matching the owned session, committed message ID and original content fingerprint can reach TTS. Audio stays in memory. Partial medical answers are never synthesized.

The token cap and manual WebSocket messages follow the [token API](https://elevenlabs.io/docs/api-reference/tokens/create), [realtime protocol](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime) and [client streaming guide](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/client-side-streaming). The documented batch 422 is a validation error and can have causes other than silence. [Batch STT reference](https://elevenlabs.io/docs/api-reference/speech-to-text/convert)

## F04, delivery and replay

- F04 pins `openai/gpt-6-luna` independently of the global LLM setting and checks returned model identity. The strict schema, fact citations, literal coverage, numeric checks, diagnosis screening, 1,000-completion-token limit and single coverage repair remain in force. The adapter uses default reasoning. Same-model upstream routing retains required parameters, denied data collection and ZDR. OpenRouter documents latency sorting. The bounded live comparison above supported retaining default routing. [OpenRouter provider selection](https://openrouter.ai/docs/guides/routing/provider-selection)
- F04 reads the pinned facts and diagnosis screening data needed for that turn. Reservation supplies recent history within the existing lock, without fetching case facts again. Reservation and commit recheck the owner and pinned publication. Commit also rechecks the lease, session state and deadline. TTS authorization and committed-reply lookup now use one SELECT and avoid loading the blueprint or profile. The shared authentication connection pool still validates each bearer. Auth failure logging omits upstream bodies.
- Only a grammatical address hint about the doctor is passed to F04. The student's profile name stays on the server. The Egyptian prompt asks for concise first-person responses, a relevant narrative for open history, calm caregiver delivery, and explicit uncertainty when a detail is undocumented. The allergy regression distinguishes a general no-known-allergies fact from evidence of a named drug exposure or reaction. A bounded validation check rejects explicit unsupported claims covered by these patterns. The tests establish these examples and structural safeguards. General semantic accuracy still requires clinical review.
- Speech-only processing uses bounded local rules. Adding a second long rendering to the strict JSON completion would spend part of the same answer budget and change the benchmarked schema. The local implementation adds no model call, migration or case-field disclosure. Lexical substitutions are checked after stripping Arabic vowel marks. Context distinguishes breathing from other uses of نفسها. Numeric rendering handles supported temperature, duration and age expressions. A bare temperature number uses the fingerprint-matched single-property question. Decimal values, ranges, negatives, doses and unrecognized values retain their precision. Canonical history and saved replies retain their text.
- Yasmine's configured voice, `eleven_v4_turbo`, the existing synthesis speed setting, and pitch preservation are retained. The current browser playback rate is 0.90×. The sample environment gives the expected public voice ID. The live runner verified the configured Yasmine ID before synthesis. No audio tags were added. Current model documentation describes v4 Turbo on the dialogue WebSocket. Support for delivery tags on this project's existing HTTP MP3 endpoint remains unverified. The local rules make no claim of general Arabic diacritization. [ElevenLabs models](https://elevenlabs.io/docs/overview/models/) · [Delivery guidance](https://elevenlabs.io/docs/overview/capabilities/text-to-speech/best-practices) · [CAMeL MLE reference](https://camel-tools.readthedocs.io/en/stable/api/disambig/mle.html)
- The previous replay callback ran after playback ended. An interrupt could discard an already downloaded clip. The old question/reply text key could also collide on repeated exchanges. New F04 history rows retain the committed message ID through F03 hydration and saving. The session cache inserts exact MP3 bytes at successful EOF, bounded to 12 clips or 16 MiB. Old ID-less rows still display. Typed replies, incomplete downloads, evicted clips and a reloaded page have no cached audio. Replay stops voice capture and makes zero synthesis requests.

## Earlier baseline and offline measurements

The supplied pre-change browser run had three accepted turns. STT took 2.39 / 2.32 / 1.55 s, F04 took 11.26 / 11.64 / 6.91 s, and TTS HTTP completion took 5.48 / 2.01 / 2.30 s. Total request durations were 19.13 / 15.97 / 10.76 s. F04 was the longest stage on each turn. These traces lack a playback-start timestamp. The supplied one-case synthetic model comparison recorded Luna at 20/20 accepted with expected intents and 5.054 s mean, and Gemini Flash Lite at 16/20 accepted and 1.469 s mean, including an accepted overclaim. Neither benchmark was repeated in this run.

Three offline Chrome runs exercised the real microphone worklet with a generated tone, the actual controller, a loopback WebSocket, a synthetic committed reply, HTTP MP3 chunks and native media playback. The first `playing` event occurred at **843, 843 and 854 ms** after the VAD-estimated end of speech. Each preceded EOF and used 24 nonfinal chunks, one commit and one synthesis request. The final run recorded these browser offsets.

| Event | Milliseconds from estimated end of speech |
| --- | ---: |
| First partial shown | −1,238 |
| End of speech | 0 |
| Final transcript / mock F04 start and committed reply / TTS request | 802 |
| First audio byte observed | 809 |
| HTML audio playing | 854 |
| Download complete | 2,020 |
| Replay requested / replay playing | 2,056 / 2,108 |

The 800 ms local silence window is included. Human transcript review time is included on manual turns. Browser telemetry uses one UUID, a monotonic clock and stage names, without question text. `playing` is a playback-start proxy. Chrome used a muted output and synthetic audio. These three offline measurements preceded the paid benchmark above. Three runs do not support a useful p95. [MDN playing event](https://developer.mozilla.org/en-US/docs/Web/API/HTMLMediaElement/playing_event)

A separate fixture exercised 20 F04 POSTs and 20 speak requests with real isolated PostgreSQL transactions and mock HTTP providers. The median and nearest-rank p95 below are milliseconds. Reservation supplies history in the same operation. The reported zero is the additional history-query time.

| Stage | n | p50 ms | p95 ms |
| --- | ---: | ---: | ---: |
| Authentication, mocked identity service | 40 | 0.32 | 0.56 |
| Read pinned session | 20 | 3.09 | 4.14 |
| Reserve message | 20 | 6.37 | 8.96 |
| Additional history lookup | 20 | 0.00 | 0.00 |
| Model adapter, mocked provider | 20 | 0.59 | 0.86 |
| Commit validated reply and events | 20 | 8.13 | 11.94 |
| Authorize speech and look up committed reply | 20 | 3.10 | 4.30 |

An earlier testing pass used two speak lookups and measured 5.40 / 8.80 ms p50 / p95. The combined query removes one round trip and checks ownership and reply identity against the same database snapshot. The local measurements include scheduling variability and do not establish a live saving.

## Regression verification and reproduction

| Check | Result |
| --- | --- |
| Before editing | 253 F04 / Point 06 tests passed in 3.09 s. TypeScript passed. |
| Final F04 / Point 06 backend suite | 298 passed in 7.03 s, 2 warnings |
| Full backend suite, including PostgreSQL | 479 passed in 16.15 s, 4 warnings, zero skips |
| Frontend TypeScript | `--noEmit --incremental false` exited 0 |
| Frontend Node regressions | 48 passed: 12 VAD, 18 conversation, 11 realtime, 7 stream/replay |
| Offline Chrome media regression | Passed again with 24 chunks, one commit, one synthesis, playing at 848 ms and EOF at 2,042 ms. The initial sandboxed Chrome startup exited before running the test. The loopback rerun passed outside that process sandbox. |
| Synthetic F04 smoke | 3/3 passed offline |
| Final live-runner regression | An offline token-free fallback scenario passed all six assertions using the final runner, real Chrome, local PostgreSQL and mocked provider transports. The separate no-call preflight verified the case pin and generated the bilingual WAV. |
| Scoped lint | ESLint passed on the seven voice TypeScript modules. Ruff passed on the voice routes/adapters, new Python scripts and new regression modules. |
| Remaining acceptance | Four-second target missed. Short mixed-language recognition unreliable. Physical output and human listening sign-off open. |

PostgreSQL regression cases cover concurrent token issuance, expiry and replenishment, cross-owner access, a changed pin or revoked publication, lost or expired leases, pause, quota, an idempotent retry, and repeated identical exchanges after history reload. A separate database connection acquired the session lock during mock inference. No lock spanned the model request. The four full-suite warnings were pytest plugin import-order, two Starlette deprecations and the expected SQLAlchemy identity conflict in the rollback probe.

Backend PowerShell commands from the workspace root follow. The test launcher suppresses project dotenv loading, redirects the legacy SQLite store into a temporary directory, and starts a password-protected disposable PostgreSQL 18 instance bound to loopback. It creates and tears down its own test schema and cluster. The offline smoke uses an in-memory repository.

```powershell
Set-Location 'C:\Users\ashra\Desktop\YA-DOK-Voice-Integration\backend'
$py = 'C:\Users\ashra\Desktop\yadok-ai\backend\.venv\Scripts\python.exe'
$pg = 'C:\Program Files\PostgreSQL\18\bin'
$targets = (Get-ChildItem tests/test_f04*.py,tests/test_point06*.py).FullName
& $py scripts/test_point06.py --postgres-bin $pg -q --tb=line @targets
& $py scripts/test_point06.py --postgres-bin $pg -q --tb=line -s
& $py scripts/point06_smoke.py
```

The F04-only smoke supports three synthetic turns. For the end-to-end benchmark, the separate live acceptance runner checks the exact approved case hash and creates a fresh PostgreSQL cluster and Chrome profile. Its default preflight uses zero provider calls. The explicit `--live` flag enables paid testing for one to four named attempts per invocation. The ten-turn allowance for this report is exhausted.

```powershell
# From backend. Offline preflight.
& $py scripts/point06_live_acceptance.py --case 'C:\Users\ashra\Desktop\yadok-ai\backend\SYN-PED-RESP-001_APPROVED.json' --turn mixed_phrase
```

The four paid invocations used that command with `--live` and, in order, `--turn history`, `--turn temperature mixed fallback`, `--turn history temperature mixed --language-trial`, and `--turn history temperature mixed_phrase --routing-trial`. The harness reports recognition, stream and lifecycle checks independently. It emits timings and outcomes without printing clinical text or credentials.

```powershell
Set-Location 'C:\Users\ashra\Desktop\YA-DOK-Voice-Integration\frontend'
node node_modules/typescript/bin/tsc --noEmit --incremental false
node scripts/test-point06-vad.cjs
node scripts/test-point06-conversation.cjs
node scripts/test-point06-stream-repair.cjs
node scripts/test-point06-browser.cjs
```

The browser regression uses installed Chrome, FFmpeg, a temporary profile and a generated microphone file. It needs no application login or provider credentials. Set `CHROME_BIN` to use another Chromium executable.

## Starting the development app

Use the existing development credentials and a **nonproduction** PostgreSQL database containing the approved synthetic case and test account. The published-case route requires the existing F03 runtime selector `live` to use the configured application database. The development-only voice gate also requires `APP_ENV=development` and `VOICE_ENABLED=true`. Frontend origin `http://localhost:3001` must be in the configured CORS origins. The example environment includes it. Existing secret files were not edited.

In the backend terminal, run

```powershell
Set-Location 'C:\Users\ashra\Desktop\YA-DOK-Voice-Integration\backend'
$env:APP_ENV = 'development'
$env:VOICE_ENABLED = 'true'
$env:YA_DOK_F03_RUNTIME = 'live'
& 'C:\Users\ashra\Desktop\yadok-ai\backend\.venv\Scripts\python.exe' -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second terminal, run

```powershell
Set-Location 'C:\Users\ashra\Desktop\YA-DOK-Voice-Integration\frontend'
npm.cmd run dev -- --hostname localhost --port 3001
```

## Three-prompt signed-in acceptance procedure

For a separately authorized human session, open the pinned synthetic case in Train on localhost:3001. Use manual transcript review for the short mixed prompt. For comparable time-to-playback measurements on the Arabic prompts, consent and enable Train auto-send. Use timing console entries only. Network exports can include credentials.

1. Ask **«ممكن تحكيلي بنتك مالها؟»**. Confirm that partial text updates while speaking, one question is saved, and the caregiver gives the case-supported open history. Let the reply download, open chat, and replay it once. Verify one original TTS request and no network request on replay.
2. Resume voice and ask **«الحرارة وصلت كام وبقالها قد إيه؟»**. Check both values and units against the approved case. Interrupt during playback. Confirm the sound stops before the microphone resumes.
3. Ask **«الكحة dry ولا ببلغم؟»**. For the case with undocumented cough type, expect first-person uncertainty and no invented negative fact. Check each turn UUID for a single committed transcript and reply, and compare `playing` against `download_complete`. Record end-of-speech-to-playing and listen to the Egyptian pronunciation and pace. A fallback turn or download-first playback should be identified as such.

## Files changed in this run

| Area | Files relative to the workspace |
| --- | --- |
| Development example | `.env.example` |
| F04 and authorization | `backend/app/ai/f04/{contracts,postgres_repository,provider,service}.py`, `backend/app/api/routes/{patient_chat,voice}.py`, `backend/app/core/security.py` |
| Voice adapters and stable history | `backend/app/services/{voice_stt,voice_tts,simulation_pg_service,simulation_service}.py`, `backend/app/simulation/engine.py` |
| Frontend | `frontend/app/simulation/preview/page.tsx`, `frontend/lib/simulation/use-f04-patient-chat.ts`, `frontend/lib/voice/{voice-api,voice-capture,voice-conversation,voice-playback,voice-realtime,voice-timing,voice-vad}.ts` |
| Smoke and isolation | `backend/scripts/{f04_cross_case_smoke,point06_smoke,test_point06}.py` |
| Backend regression coverage | `backend/tests/{test_f04_core,test_f04_provider,test_point06_pg,test_point06_realtime,test_point06_replay_speech,test_point06_stt,test_point06_tts,voice_repo_fixture}.py` |
| Browser and frontend regressions | `frontend/scripts/{test-point06-browser,test-point06-conversation}.cjs`, `frontend/tests/voice-browser.mjs`, `frontend/tests/{voice-realtime,voice-stream-repair}.test.cjs` |
| Live acceptance update | `backend/scripts/point06_live_acceptance.py`, `frontend/tests/voice-live.mjs`, `backend/app/main.py`, `backend/app/api/routes/voice.py`, `backend/tests/{test_point06_realtime,test_point06_pg}.py` |
| Handoff | `docs/POINT06_COMPLETION.md` |

The existing uncommitted implementation was the starting point. The pre-existing backups, audio files and workspace SQLite database were left in place. No migration, deployment, commit, push, merge or production data change was performed.
