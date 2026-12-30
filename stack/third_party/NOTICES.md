# Third-party notices

When code, prompt text or a design is taken from an
open-source project, record it here: project, URL, licence, what was used, and where it lives.
Projects without a licence file are studied for approach only; nothing is copied from them.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| openclaw | https://github.com/openclaw/openclaw | MIT | Discord send with `nonce` + `enforce_nonce` so a 5xx retry returns the original message instead of posting twice; voice-message waveform (`generateWaveformFromPcm`, 256 samples) and the `flags: 8192` voice-message upload flow. Re-written in Python. | `stack/bridge/transport.py` (Discord send, `VOICE_WAVEFORM`, voice send) |
| anima-bots (ztm-njau) | https://github.com/ztm-njau/anima-bots | MIT | "Has he finished talking?" heuristics (wait longer after 然後/commas, shorter after ?/晚安), rhythm factor, per-character typing time, interrupt carry-over note. Word lists converted to Traditional Chinese (Taiwan). | `stack/bridge/reply_pacing.py` |
| MaiBot (Mai-with-u) | https://github.com/Mai-with-u/MaiBot | GPL-3.0 | Per-context debounce wait profiles and quiet threshold (numbers); private quote-reply probability formula and coefficients (rewritten in Python, coefficients kept as is). | `stack/bridge/reply_pacing.py` (`PROFILES`/`ACTIVE_WINDOW`, the quote-reply roll); `stack/bridge/xl_channel.py` (calls the same quote-reply roll) |
| zo-discord (JackALaing) | https://github.com/JackALaing/zo-discord | MIT | Pause while the user is typing (`on_typing`), 10 s typing timeout. | `stack/bridge/discord_gateway.py`, `stack/bridge/reply_pacing.py` (`TYPING_IDLE`) |
| dsh-im-humanize (john-walks-slow) | https://github.com/john-walks-slow/dsh-im-humanize | MIT | Read delay (faster when the chat is active) and clearing the typing indicator after the last bubble. | `stack/bridge/reply_pacing.py`, `stack/bridge/transport.py` |
| dsh-qq-waifu (Daphne999) | https://github.com/Daphne999/dsh-qq-waifu | MIT | Outbound de-duplication idea: identical text to the same channel within a short window is sent once (our window: 8 s, ≥10 chars). | `stack/bridge/transport.py` |
| dafeiyu-qqbot (zou-hong-run) | https://github.com/zou-hong-run/dafeiyu-qqbot | MIT | Merge cap: stop waiting once the merged burst reaches 1600 characters. Only the number and idea; no 大肥魚 character text. | `stack/bridge/reply_pacing.py` (`MAX_CHARS`) |
| fish-sessionless (mochi-fish) | https://github.com/mochi-fish/fish-sessionless | MIT (Copyright (c) 2026 mochi-fish contributors) | Author-mark rules a/m/x from `docs/zh/bridge/routing.md` (strictest mark wins in a batch, unidentified speakers count as someone else, never decide by nickname); `im_send` outcomes sent/notsent/unknown/refused and "the bridge never resends". Re-written in Python; mark names changed to owner/other/mixed/unknown. | `stack/bridge/line_audience.py` (`classify`), `stack/bridge/line_outbox.py` (states) |
| dsh-qq-direct (jiunian920) | https://github.com/jiunian920/dsh-qq-direct | MIT (Copyright (c) 2026 jiunian920 and contributors; portions from qq-bridge v0.1.5, MIT) | Outgoing ledger state machine pending→sending→sent/failed/unknown, `INSERT OR IGNORE` de-duplication, "on restart sending becomes unknown and is never replayed" (`docs/ARCHITECTURE.md`). Re-written in Python on the bridge SQLite. Upstream qq-bridge is now PolyForm Noncommercial: nothing taken from it. | `stack/bridge/line_outbox.py` (`reserve`, `mark`, `recover_on_start`) |
| dsh-superagent-prototype (DeepSeek Harness Team) | https://github.com/deepseek-ai/dsh-superagent-prototype | MIT (Copyright (c) 2026 DeepSeek Harness Team) | Idempotent delivery from `src/app/delivery.ts`: the delivery key is derived only from the request id (`messageId = 'dsh-superagent:' + requestId`) and is checked before sending, so a retry can never deliver twice. Re-written in Python as `ob:{request_id}:{bubble}`. | `stack/bridge/line_outbox.py` (`key_of`, `reserve`, `mark(key, "sending")`) |
| Discord / LINE API docs | https://discord.com/developers/docs, https://developers.line.biz/en/reference/messaging-api/ | Public docs | `message_reference` quote reply, typing intent; LINE `X-Line-Retry-Key` (409 = already accepted) and `quoteToken`. | `stack/bridge/transport.py` |
| Bai-Cute big-blue-fish-desktop-pet | https://github.com/Bai-Cute/big-blue-fish-desktop-pet | Since commit `0a28a9aed5f4` the project is under MIT + NO CLAUDE License (LicenseRef-MITNC-1.0): take nothing from it any more. | Lunar festival dates are our own offline table (computed with .NET ChineseLunisolarCalendar, 2026–2030). Still used, idea only: wait until the user has stopped typing for a few seconds before a bubble. | `stack/bridge/line_pet_presence.py` (`typing`, setting `bubble_pause`) |
| MerZlin dsh-pet-indesktop | https://github.com/MerZlin/dsh-pet-indesktop | MIT | `pet/quiet_mode.py` QuietState (enter / remember with a cap / take a snapshot / ack only after delivery) for bubbles blocked by do-not-disturb or games; dHash (9×8 grey, left>right bits, Hamming distance) from `pet/proactive/__init__.py` to skip OCR when the screen has not changed. Re-written in Python with our own names. | `stack/bridge/line_pet_presence.py`, `stack/bridge/line_pet_worker.py` (`hold_tick`), `stack/bridge/line_desk_screen.py` (`dhash`, `hamming`), `stack/bridge/line_desk_voice.py` |
| DyberPet (ChaozhongLiu) | https://github.com/ChaozhongLiu/DyberPet | GPL-3.0 | Approach only (no code copied): idle actions weighted by how far their energy level is from the pet's mood (×^difference) and moving less when the mood is low. Levels and mood mapping are our own. | `stack/bridge/line_pet_act.py` (`LIVELY`, `SLEEPY`, `MOOD_LEVEL`, `MOOD_MOVE`) |
| B (AhmadHassan-BTed) | https://github.com/AhmadHassan-BTed/B | MIT | Idea from `brain/llm.py`: never say the same proactive line twice (content-hash de-duplication). Ours compares text with punctuation and spaces removed against the last 30 bubbles. | `stack/bridge/line_pet_presence.py`, `stack/bridge/line_pet_worker.py` |

 Copied data first, then projects used for approach only (no code copied).

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| OpenCC (BYVoid) | https://github.com/BYVoid/OpenCC | Apache-2.0 | **Copied data**: `STCharacters.txt`, `TSCharacters.txt`, `STPhrases.txt`, `TWPhrases.txt`, `TWVariants.txt` (licence kept next to them). One-to-one simplified→traditional character pairs generated into the search fold table (Taiwan variants applied, e.g. 伪→偽); a small longest-phrase-first s2twp converter for eval data. | `stack/third_party/opencc/` (`gen_fold.py`, `s2twp.py`), `stack/bridge/line_fold_data.py`, `line_facts.set_opencc` |
| deepseek-desktop-pet (sjmsltx) | https://github.com/sjmsltx/deepseek-desktop-pet | MIT | Approach only: critical facts are never evicted (`memory_fact_evict`). | `line_memreuse.is_critical`, `line_context.small_block` |
| ebbingflow (MMX920) | https://github.com/MMX920/ebbingflow | Apache-2.0 | **Test cases** adapted: relative-time golden cases (`tests/test_temporal_goldens.py`) rewritten as Traditional Chinese phrases; our code is not changed by them (gaps only reported). | `stack/bridge/tests/test_reuse_mem.py` (`GOLDENS`, `KNOWN_GAPS`) |
| Ombre-Brain (P0luz) | https://github.com/P0luz/Ombre-Brain | MIT | Approach only: the extractor reports evidence line numbers and the system takes the original words by number. | `line_memreuse.resolve_evidence`, `line_memory.review` |
| graphiti (getzep) | https://github.com/getzep/graphiti | Apache-2.0 | Approach only: different numbers, dates or qualifiers are different facts, never duplicates (rule layer + extraction rule). | `stack/bridge/line_memreuse.py` |
| mem0 (mem0ai) | https://github.com/mem0ai/mem0 | Apache-2.0 | Approach only: do not extract the assistant's own words as user facts; keep facts mentioned in passing. Rules written in our own words. | `stack/bridge/line_memreuse.py` |
| memory-palace-gateway (wave2234) | https://github.com/wave2234/memory-palace-gateway | CC BY-NC-SA 4.0 since commit `62b0f277906b`, MIT when we read it earlier. Do not copy its code | Approach only: bigram overlap + embedding near-duplicate thresholds (re-calibrated for the model in use), top-k neighbour comparison, query splitting, alias groups. | `stack/bridge/line_consolidate.py`, `line_memreuse.split_query`/`expand_aliases` |
| JioNLP (dongrixinyu) | https://github.com/dongrixinyu/JioNLP | Apache-2.0 | The rule table of its `time_parser` (a vague time word gives a range, not one day), adapted to Traditional Chinese (Taiwan) in our own code. The package is not installed. | `stack/bridge/line_when.py` (`parse`) |
| astrbot_plugin_memory_companion (menglimi) | https://github.com/menglimi/astrbot_plugin_memory_companion | MIT | Approach only: open topics that expire, admit "I don't remember" instead of inventing. | `stack/bridge/line_memreuse.py`, `line_context.certainty` |
| kiwi-mem (LucieEveille) | https://github.com/LucieEveille/kiwi-mem | AGPL-3.0 | Approach only (nothing copied, licence is AGPL): record the moment of strong emotion as an episode with feeling and cause. Prompt and word list are our own. | `line_memreuse.EMOTION_RULE` |
| persona_drift (likenneth) | https://github.com/likenneth/persona_drift | No licence | Method only (nothing copied): one fixed probe set re-asked every time. | `persona_drift_probes.json` |

Considered but not used:

- MaiBot: its probabilistic style switching was not used (our caps are deterministic).

- Windrecorder (https://github.com/yuka-friends/Windrecorder, GPL-2.0) and screenpipe (https://github.com/screenpipe/screenpipe,
  commercial licence): "screen unchanged, skip OCR" layers compared; MerZlin's dHash was used instead.
- dsh-whale-eyes (https://github.com/Lh1314-China/dsh-whale-eyes, MIT): UIA screen summary and password-field check;
  reviewed, not taken.

One brain engine. The profile runtime is adapted code; the plugin interface copies the shape of the 大肥魚 family of DSH plugins (no JS code copied, shape re-implemented in Python).

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| xiaokeai (liupig) | https://github.com/liupig/xiaokeai @ `8252daf7f45bba8c8f564f1be8ba2bff5d745dbb` | Apache-2.0 | **Adapted code, modified**: `companion/backend/app/modules/harness/service.py` class `Runtime` (launch tuple + restart when it changes, dead-child check, per-turn lock, "invalid" session marker after an abort). Changes: one runtime per profile, never queue (busy → 409), marker answers 410 rotate, SDK reached through `Runner._run_resuming`, comments in Traditional Chinese. | `stack/bridge/dsh_service.py` (`OneBrainRuntime`) |
| dsh-dafeiyu-life (minedalang) | https://github.com/minedalang/dsh-dafeiyu-life | MIT | Shape only: plugins register tools, add hooks around a turn (`ctx.on`), keep their own state, never take over the persona; plugin errors are logged, not swallowed (their issue #6). | `dsh_service.OneBrainPlugin` (`rows`, `before_turn`, `after_turn`, per-group state folder) |
| dsh-fish (mochi-fish) | https://github.com/mochi-fish/dsh-fish | MIT | Shape only: `systemPrompt.section(name, order, text)` ordered prefix sections; identity section at order 8500. | `OneBrainPlugin.sections`, `PersonaPlugin.ORDER` |
| dafeiyu-qq-bot `plugins/dsh-memory` (nanbengxian-cyber) | https://github.com/nanbengxian-cyber/dafeiyu-qq-bot | MIT | Approach only: content that changes every turn goes to the user-side tail, the fixed prefix stays cacheable. | `OneBrainRuntime.run` (plugin tail before `---`) |

 These packages are installed, unmodified, into the
local package store `runtime/dsh-lab/store` (npm `--ignore-scripts`) and copied into each profile's DSH home by
`dsh_service.install_native`; none of their code is copied into this repo unless a row says "adapted". They run inside the DSH runtime only.

| Project | Version | Licence | Use | Where |
|---|---|---|---|---|
| dsh-windows-mcp (helloHub1212) https://github.com/helloHub1212/dsh-windows-mcp | 0.2.9 | MIT | Bundle the engine installs for profiles with `windows_mcp`; the engine writes the same `dsh-windows-mcp.state.json` / `.settings.json` content that program would write itself. Not in this repo: `setup.ps1` downloads the unchanged npm package to `runtime/dsh-onebrain/native`. | `dsh_service.ob_native_names`, `_windows_mcp_home_files` |
| dsh-mem0 (light-cheng) https://github.com/light-cheng/DSH-Mem0 | 0.5.1 | MIT | Read for the mem0 spec only (not loaded). | — |


 No code was copied from any of these; all of it is re-implemented in Python. Sources are
listed so the credits are kept.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-dafeiyu-life (minedalang) | https://github.com/minedalang/dsh-dafeiyu-life | MIT | Approach only: `main-session-bridge.mjs` L111-116 (an index of N real events, marked "not instructions", details looked up on demand); `long-term-memory.mjs` L704-765 recall parameters (relative today/yesterday/day before, a day, from/to at most 31 days, intent, limit); "no hit, say so"; `verified-life-facts.mjs` L35-47 receipts (what was already shared); `verifyLifeOutbound` L180-222 (check "I read ..." claims against the record). | `line_ownlife.life_digest`, `life_recall` / `_window`, `_mark_shared` |
| AIRI (moeru-ai) | https://github.com/moeru-ai/airi | MIT | Approach only: flat bullet context (`context-prompt.ts`), not XML. | `LIFE_HEADER` + `- ...` lines |
| malleable-memory (zbkyj) | https://github.com/zbkyj/malleable-memory | MIT | Approach only: when it does not fit, shrink each item to a ~60-character short form before dropping items. | `life_digest` (`SHORT_CHARS`) |
| Generative Agents (joonspk-research) | https://github.com/joonspk-research/generative_agents | Apache-2.0 | Approach only: interview mode uses the question itself as the retrieval focus (`converse.py`-276). | `recall_trigger`, `life_recall` scoring |
| Letta (letta-ai) | https://github.com/letta-ai/letta | Apache-2.0 | Approach only: date filters on memory search; "look at memory first, then search". | `life_recall` (`day` / `start` / `end`) |
| SillyTavern | https://github.com/SillyTavern/SillyTavern | AGPL-3.0 | Reference only (no code): the cooldown idea for recently mentioned entries. | `ownlife_mentions`, `chat_cool_hours` |
| Smart-Memory | (SillyTavern extension) | AGPL-3.0 | Reference only (no code). | — |
| "regret" blog post on daily handover notes | (no licence) | none | Reference only; no text copied. | — |


No code copied; prompts and rules re-written in Chinese for our data. Models are downloaded into `runtime/models` (local only, not in the repo).

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Graphiti (getzep) | https://github.com/getzep/graphiti | Apache-2.0 | Approach only: `dedupe_nodes` rule "same real-world thing only; when unsure, say no" for alias candidates; `valid_at`/`invalid_at` idea for marking which version is newer. | `line_aliases`, `line_context.refresh_versions`/`vtag`, `line_consolidate.version_pairs` |
| deepseek-desktop-pet (sjmsltx) | https://github.com/sjmsltx/deepseek-desktop-pet | MIT | Approach only: `GATE_MIN_COVERAGE` (share of query words a memory must cover before it is recalled), re-calibrated on our data together with a null-anchor z score. | `line_inner.lexical_ok`, `line_inner._null_z` |
| CaMeL (google-research) | https://github.com/google-research/camel-prompt-injection | Apache-2.0 | Approach only: what may be acted on is fixed from the user's own words before any outside content is read, and content read later cannot widen it. No code taken. | `xl_hands`, `xl_trash.his_word` |
| Graphiti (getzep) | https://github.com/getzep/graphiti | Apache-2.0 | Approach only: bi-temporal edges (an outdated fact gets `invalid_at` and stays queryable; the new fact is a separate record). Our version keeps the live id on the new text and moves the old text to a `<id>:v<n>` row with `invalid_at`/`superseded_by`. | `xl_mem_server.Store.update`/`versions` |
| mem0 (mem0ai) | https://github.com/mem0ai/mem0 | Apache-2.0 | Approach only: per-memory history events (ADD/UPDATE/DELETE); we add ARCHIVE/RESTORE events and archive instead of deleting. | `xl_mem_server.Store.delete`/`restore`/`history` |
| dsh-mem0 (0Junze0) | https://github.com/0Junze0/dsh-mem0 | MIT | Approach only: nightly run order (snapshot, near-duplicate pairs to the model, supersede keeps the old version), and the answer token budget floor for a thinking model. | `line_consolidate.answer_budget`, `line_nightly` hooks |
| embeddinggemma-2 (Google) | https://huggingface.co/google/embeddinggemma-2 (GGUF: https://huggingface.co/ggml-org/embeddinggemma-2-GGUF, `embeddinggemma-2-Q8_0.gguf`) | Apache-2.0 | Model weights (Q8), used unchanged to find memories. Not in this repo: stored under `runtime/models/gguf`. | `stack/bridge/line_embed.py` |
| llama.cpp (ggml-org), release b13759 | https://github.com/ggml-org/llama.cpp | MIT | The prebuilt `llama-server` program (CPU files only), used unchanged to run the model above. Not in this repo: stored under `runtime/models/gguf`. | `stack/bridge/line_embed.py` |


- bigfish_starmemory reinforced half-life (MIT) and Pseudolife-MCP `freshness.py` (Apache-2.0): time-based fading of her own life notes. A first version was written, then removed; no code from either was kept.
- MemoryBooks (AGPL-3.0): Traditional Chinese episode prompt; not copied (AGPL); our prompt is self-written.
- semantic-router (aurelio-labs, MIT, https://github.com/aurelio-labs/semantic-router): example-based routing for casual turns; our null-anchor z score was used instead.
- MemoryBank (MIT) forgetting curve, Generative Agents recency weight (Apache-2.0): not used (no simulated forgetting).


No code copied; rules re-written in Chinese for our data.


 No code copied unless stated.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-fish-soul (Britneycode) | https://github.com/Britneycode/dsh-fish-soul | none found (no licence file) | Approach only (issues #75, #76): a plan is not a fact; the companion's own "I'll go do X" / "I can't do X" is not stored. Rules re-written in Chinese; no prompt text or code copied. | `stack/bridge/line_memreuse.py` |
| Letta (letta-ai) | https://github.com/letta-ai/letta | Apache-2.0 | Approach only: `block_history` keeps every earlier version of a block; here an edited archive message keeps its old text in `archive_versions`. | `line_context._keep_old_versions` |
| OpenCC (BYVoid) | https://github.com/BYVoid/OpenCC | Apache-2.0 | Already listed above; this project adds a small local exceptions table for two wrong conversions (our own data). | `stack/third_party/opencc/s2twp.py` |

 No code copied.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| LiteLLM (BerriAI) | https://github.com/BerriAI/litellm | MIT | Approach only: router `fallbacks` - try the primary model, on error retry once on a listed backup and log which one answered. | `xl_quick.ask_quick` |
| Open WebUI | https://github.com/open-webui/open-webui | BSD-3-Clause (with branding clause) | Approach only: a separate "task model" setting for small background calls (titles, tags), independent of the chat model. | `stack/bridge/xl_quick.py` |

 No code copied.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Fluent Bit (tail input `db` option) | https://docs.fluentbit.io/manual/pipeline/inputs/tail | Apache-2.0 | Approach only: remember file + byte offset in a small database, resume there after a restart, read only complete lines (at-least-once). | — |
| OpenTelemetry Collector filelog receiver | https://github.com/open-telemetry/opentelemetry-collector-contrib | Apache-2.0 | Approach only: checkpoint offsets through a storage extension; a brand-new reader has an explicit start position. | — |
| LiteLLM (SpendLogs) | https://github.com/BerriAI/litellm | MIT (non-enterprise parts) | Approach only: record spend at the one exit every caller goes through (here the DSH service's per-task audit line), not in each client. | `dsh_service.audit` |

 No code copied; structure re-written in Python.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-world (chenkezhen480) | https://github.com/chenkezhen480/dsh-world | MIT | Approach only: persona split into `## ` sections and rendered with empty sections skipped; the self-written zone is read only when a session starts; self-edits refused when the heading changes or a size cap is hit (`selfWriteRefusal`); a copy is kept before every self-edit (`keepSelfCopy`). | `xl_persona.split_sections`/`render_sections`/`write_section`/`begin_generation` |
| dsh-agent-soul (danshuyue) | https://github.com/danshuyue/dsh-agent-soul | its own licence 1.2, some parts MIT | Idea only (no text or code): layer order boundary > persona > memory > per-turn notes, persona closest to the fixed prefix. | `xl_persona.system_prefix` order |
| Letta (letta-ai) | https://github.com/letta-ai/letta | Apache-2.0 | Approach only: `read_only` memory blocks (zone ① principles cannot be written by her) and keeping every earlier version of a block. | `xl_persona` zone ①, `persona_versions` |
| SillyTavern | https://github.com/SillyTavern/SillyTavern | AGPL-3.0 | Approach only: character-card version numbers are kept as metadata and never sent in the prompt. No code copied. | `xl_persona.system_prefix` (no version text) |
| xiaokeai (liupig) | https://github.com/liupig/xiaokeai | Apache-2.0 | Approach only: per-turn brief laid out as fixed slots with a cap each. No code copied. | `stack/bridge/xl_scene.py` |
 No code copied; rules written in our own words, rule-only (no model calls).


 No code copied; re-written in Python.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-wechat-bridge-enhanced (jidesann-source; from Yuuyuko-uu/dsh-wechat-bridge via thawline) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced | MIT | Approach from `lib/host.js`: the chat adapter POSTs inbound messages to a local host, long-polls an outbox (capped wait, returns at once when something is ready), acknowledges each delivery, and sends a heartbeat; the host only listens on loopback with a bearer token. | `stack/bridge/xl_host.py` (`Host.receive`/`take`/`ack`/`heartbeat`, `HostHandler`, `POLL_CAP`) |
| dsh-superagent-prototype (DeepSeek Harness Team) | https://github.com/deepseek-ai/dsh-superagent-prototype | MIT | Same idea as the row above for `line_outbox`: one request id per inbound message, delivery keys derived only from it, so a resend or a duplicate reply is never delivered twice. | `xl_host.Host.request_id_of`, `enqueue_reply` (skips keys that are no longer pending) |
| dsh-im-humanize (john-walks-slow) | https://github.com/john-walks-slow/dsh-im-humanize | MIT | Looked at for `message_break` / typing; nothing copied here. Bubble splitting is our own (blank lines, overflow merged into the last bubble). | — |

Looked at and not copied for xl-host: OpenClaw gateway, dsh-im, addozhang/dsh-discord, T0086/dsh-bridges. Releasing one bubble per reply at a time and the "reply-to table" keyed by request id are our own.

 No code copied; rules written in Python.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-budget (PerryLink) | https://github.com/PerryLink/dsh-budget | Apache-2.0 | Approach only: a hard monthly cap checks before the model call and short-circuits with a fixed text; it blocks, it never swaps in a cheaper model. Here the check sits at the one DSH exit (`Dsh.task`) and uses our own Python ledger. | `dsh.cap_check`, `line_spend.turn_gate`, `dsh.DshCapped` |
| dsh-llm-fallbacks (omdsh-dev) | https://github.com/omdsh-dev/dsh-llm-fallbacks | MIT | Approach only: switch to a listed backup only on given error codes (billing, quota, 429, 5xx, timeout), and log which one answered. | `xl_guard.run_turn`, `dsh_service.backup_profile` |
| model-failover-manager (liaoyuqing) | https://github.com/liaoyuqing/model-failover-manager | Apache-2.0 | Approach only: after a failure, keep using the backup for a while, then health-check the primary again at the start of a turn. | `xl_guard.note_fallback`/`use_backup_now` (setting `ob_fallback_probe_min`) |
| LiteLLM (BerriAI) | https://github.com/BerriAI/litellm | MIT (learn only) | Approach only: error fallbacks and budget routing are two separate mechanisms. Only the error one is built here; reaching the budget never routes to another model. | `xl_guard.run_turn` (the cap never falls back) |
| dafeiyu-qq-bot (nanbengxian-cyber) | https://github.com/nanbengxian-cyber/dafeiyu-qq-bot | MIT | Approach only: other people's messages get a restricted tool list. Built as the `limited` profile. | `stack/bridge/dsh_service.py` (`OB_ROWS_OFF_LIMITED`) |

 No code copied; rules written in Python.

reply_pacing constants: the numbers in `reply_pacing.py` are now panel settings (`rp_pace_*`, defaults = the old values). Source of each:

| Constant (setting) | Value | Source | Licence |
|---|---|---|---|
| `PROFILES` (`pace_wait_scale` multiplies them) | fast 1/3/1, natural 2/5/2, steady 4/7/4 s | MaiBot (Mai-with-u) per-context wait profiles (quiet / active / same sender) | GPL-3.0 (numbers and idea only) |
| `ACTIVE_WINDOW` (`pace_active_window`) | 30 s | MaiBot quiet threshold | GPL-3.0 (number only) |
| `RHYTHM_FACTOR`, `RHYTHM_CAP` (`pace_rhythm_factor`, `pace_rhythm_cap`) | 1.4, 2.5 | anima-bots rhythm factor | MIT |
| `TYPING_IDLE` (`pace_typing_idle`) | 10 s | zo-discord (JackALaing) `_TYPING_TIMEOUT` | MIT |
| `TYPING_CAP_FACTOR` (`pace_typing_cap`) | 2 | our own: "still typing" never waits forever | — |
| `MAX_CHARS` (`pace_max_chars`) | 1600 | dafeiyu-qqbot (zou-hong-run) `MAX_CHARS` merge cap | MIT |
| `POLL` (`pace_poll`) | 0.25 s | our own | — |
| `FLOOR_CAP` (`pace_floor_cap`) | 15 s | our own cap on the read + typing delay (idea from dsh-im-humanize read delay) | MIT (idea) |
| `LINE_FLOOR_RESERVE` (`pace_line_reserve`) | 3 s | our own (LINE reply-token deadline) | — |

MaiBot is GPL-3.0. Taken from it (see the main table above): the wait numbers in this table and the quote-reply probability formula with its coefficients (rewritten in Python, coefficients unchanged). No MaiBot source file is copied. This project is AGPL-3.0: section 13 of GPL-3.0 and of AGPL-3.0 allow the two to be combined, so `reply_pacing.py` keeps this credit and stays as it is.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-im-humanize (john-walks-slow) | https://github.com/john-walks-slow/dsh-im-humanize | MIT | Approach only: messages that arrive while the model is still answering are queued and handed to the next turn together, not one turn each. Here only what is already queued is merged, so it adds no waiting. Paste-segment collection is one shared implementation (`line_deliver.paste_run`/`paste_left`/`paste_wait`); both `xl_turn` and `reply_pacing` call it, there is no second collection window. | `xl_turn.TurnFlow.before` (settings `xlt_burst_merge`, `xlt_burst_parts`), `reply_pacing._rows`/`gather` |
| dafeiyu-qqbot (zou-hong-run) | https://github.com/zou-hong-run/dafeiyu-qqbot | MIT | The same 1600-character merge cap, shared through `reply_pacing.MAX_CHARS`. | `xl_turn.TurnFlow.before` |
| xiaokeai (liupig) | https://github.com/liupig/xiaokeai | Apache-2.0 | Uses `xl_spoken.gate` for the new path; adds nothing copied. Approach only: "cancel the running turn, drop its answer, keep the session" (its abort; see the `OneBrainRuntime` row). | `xl_finish.finish_reply_async`, `xl_turn.TurnFlow.cancel` |
| openclaw | https://github.com/openclaw/openclaw | MIT | Approach only: chat commands are matched in the gateway before the agent runs; a matched fixed command never reaches the model. | `xl_commands.TABLE`, `xl_turn.TurnFlow.route` |
| cc-connect (chenhg5) | https://github.com/chenhg5/cc-connect | see repo (learn only) | Approach only: a chat bridge handles `/` commands in the bridge layer from one command table. Licence not re-checked; nothing copied. | `xl_commands` |

Looked at and not copied: dsh-wechat-bridge `host.js` command handling (it forwards everything except `/new`; our table is wider); addozhang/dsh-discord slash commands (Discord application commands, not text commands). The command rows are this project's own list.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| xiaokeai (liupig) | https://github.com/liupig/xiaokeai @ `8252daf7f45bba8c8f564f1be8ba2bff5d745dbb` | Apache-2.0 (Copyright 2026 xiaoke.ai contributors) | **Adapted code, modified**: `services/llm.py` `TagStreamParser` (strip `[kind:payload]` stage marks). Changes: tool-residue tags stripped, `[SILENT]` handling added (our own). | `stack/bridge/xl_spoken.py` |
| xiaokeai (liupig) | same commit | Apache-2.0 | **Adapted code, modified**: `harness/service.py` `CUT_AFTER_TURNS=36` / `should_cut` / identity = sha256 of the stable prefix / `session_label` (`name` for generation 0, else `name-N`); `harness/memory.py` `estimate_tokens` ((UTF-8 bytes + 1) // 2) and `continuity()` (user lines matching preferences, assistant lines matching promises, excerpt[:240], last 8 per kind). Changes: keywords in Traditional Chinese; three more triggers (daily hour, host down > 10 min, last input too large) written here; the handoff note is shown once per generation. | `stack/bridge/xl_rotate.py` |
| dsh-wechat-bridge-enhanced (jidesann-source) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced | MIT | Approach only (already listed above): the Discord side long-polls `/outbox`, sends one bubble, then acks it. No new code copied. | `stack/bridge/xl_channel.py` (`pump_once`, `deliver`) |
| discord.py (Rapptz) | https://github.com/Rapptz/discord.py | MIT | Library already used by `discord_gateway.py`; nothing new copied. | — |
| dsh-im-humanize (john-walks-slow) | https://github.com/john-walks-slow/dsh-im-humanize | MIT | Not copied. Bubble splitting reuses this project's own `line_deliver.self_bubbles` / `chat_bubbles` (her blank lines mark bubble edges, the same idea as `message_break`), so the old and new Discord paths share one splitter and one set of panel settings. | `xl_host.plan_bubbles` |

Looked at and not copied: OpenClaw gateway and dsh-im (a silent turn is an empty reply; same idea as `[SILENT]` here), addozhang/dsh-discord (no pair code, allow-list only). The Discord pair code, restart note, paste-segment merge inside xl-host, chart upload, and falling back to the old path when xl-host is down are our own.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| openclaw | https://github.com/openclaw/openclaw (docs: concepts/multi-agent) | MIT | Approach only: every agent has its own state directory (auth, sessions) and "never reuse agentDir across agents". Here `_validate_profiles` refuses shared folders or memory, overlapping session prefixes, and `windows_mcp` for any group but the first (there is one desktop). No code copied. | `dsh_service._validate_profiles` |
| mem0 (mem0ai) | https://github.com/mem0ai/mem0 | Apache-2.0 | Approach only: the fact categories of `configs/prompts.py` `FACT_RETRIEVAL_PROMPT` (preferences; names, relationships, dates; plans and intentions; activities; health; work), and "greetings and small talk give no fact". Turned into our own sentence rules (no model call); keywords written here in Traditional Chinese. | `stack/bridge/xl_rotate.py` |
| dsh-session-continuity (ymck-x) | https://github.com/ymck-x/dsh-session-continuity @ 0.3.2 | MIT | Approach only (`index.js` `renderPointer`, `readContinuity`): the pointer opens with "background, ignore if unrelated", and carries the last user message clipped to a byte budget. Here: the two usage rules at the top of the note, and the "he just sent a long message you did not answer" line with its first N characters. No code copied. | `stack/bridge/xl_rotate.py` (`LABEL`, `Rotation.continuity`, `long_input`) |
| dsh-wechat-bridge-enhanced (jidesann-source) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced | MIT | Looked at: auto room change carries the last 6 turns. Not copied: whole turns would bring the long chatter back; only the missed message's opening is kept. | — |
| xiaokeai (liupig) | https://github.com/liupig/xiaokeai @ `8252daf7f45bba8c8f564f1be8ba2bff5d745dbb` | Apache-2.0 | Still the base of `continuity()`; changed here: promise lines cut to the matching sentence, at most 3, hypotheticals and suggestions dropped; preference lines joined by short-fact lines. | `stack/bridge/xl_rotate.py` |

Looked at and not copied: OpenClaw memory (pre-compaction memory flush, dated notes loaded on `/new`) needs a model turn and files on disk; Letta/MemGPT (pinned "human" block, recursive summary of evicted messages, old messages searchable) needs a summary call.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-wechat-bridge-enhanced (jidesann-source) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced | MIT | Approach only: `host.js` lands a message before acting on it and removes it only after the ack; a retry is recognised by its id. Here the same idea is used for post-turn work: xl-host writes one row per turn into a shared-DB outbox (`INSERT OR IGNORE` on the request id), the bridge marks each step done, and Open WebUI history uses message ids derived from the request id (uuid5), so a redo after a crash cannot write twice. No code copied. | `stack/bridge/xl_after.py`, `webui.WebUI.record_exchange(ids=)` |
| dsh-im-humanize (john-walks-slow) | https://github.com/john-walks-slow/dsh-im-humanize | MIT | Approach only: outbox retries have a fixed cap and a back-off; after the cap the item is kept as failed for inspection instead of retried forever. Numbers are our own (3 attempts, 30 s x attempt, 300 s stale reclaim, 7 days kept). | `xl_after.MAX_ATTEMPTS` / `BACKOFF` / `STALE` / `KEEP` |
| openclaw | https://github.com/openclaw/openclaw | MIT | Approach only: hooks around a turn. Post-turn hooks run after delivery and their failure never affects the reply already sent. | `xl_turn.TurnFlow.answered` -> `xl_after.Writer` (post-turn) |
| Transactional outbox pattern (general) | https://microservices.io/patterns/data/transactional-outbox.html | pattern, no code | Write the side effect as a row in the same database, relay it from a separate worker, make the consumer idempotent. The atomic claim uses SQLite `UPDATE ... WHERE state='new'` and its rowcount. | `xl_after.claim` / `run_row` |

Looked at and not copied: OpenClaw's command lane and dsh-wechat-bridge `host.js` command handling (both handle commands in the gateway; here `xl_channel.route` already keeps every command on the old path, so no runner/fast lane is wired into the standalone xl-host); dsh-im outbox delivery retries (already reused through `discord_outbox`). The cancelled-turn note (`VOID_NOTE`) and removing the cancelled answer from the continuity excerpts (`xl_rotate.Rotation.void`) are our own: none of the looked-at projects can delete a single turn from a running agent session either.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| openclaw | https://github.com/openclaw/openclaw @ `4feec6a9080ceccb8fff1653e46c141c1c936cc0` (2026.12.3) | MIT | Approach only. `src/agents/failover/context-overflow.ts` `isContextOverflowError`: prefer structured fields (`failoverReason`, `classification.kind`) over matching error text, so `long_input` is now read only from the flag `dsh_service` sets and `DshTaskBrain` passes up. `src/agents/embedded-agent-runner/run/overflow-context-recovery.ts`: an overflow is recovered and the same turn retried with a fixed cap; `isCurrentAttemptReplaySafe`: a turn that already ran tool actions is not replayed. Here the recovery is a new session plus the handoff note (OpenClaw compacts in place), capped at 1 resend, and setting `ob_long_resend=no_tools` follows the replay-safe rule. No code copied. | `stack/bridge/xl_host.py` (`think`, `_resend_ok`, `resend_id`), `stack/bridge/xl_rotate.py` (`Rotation.resend`, `long_input`) |
| dsh-session-continuity (ymck-x) | https://github.com/ymck-x/dsh-session-continuity @ 0.3.2 | MIT | Looked at again: `clipBytes` only appends "…" when it clips the last message. Changed here on purpose: the missed line says in words that the rest exists (`MISSED_CUT`), because "…" alone read as "he did not finish". No code copied. | `stack/bridge/xl_rotate.py` (`MISSED_CUT`) |
| dsh-wechat-bridge-enhanced (jidesann-source) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced @ `f522fe55dc4dfcc4e9cfb9256f5ed2d8a93c391d` (1.4.0-enhanced.7) | MIT | Looked at: `shouldAutoRotateSession` rotates only after a normal turn (turn count or context peak 60000) and never resends; `planRetryOnFailure` retries only the WeChat send. Not copied; it is the reason our 60000 input rotation exists alongside the resend. | — |
| Python `sqlite3` documentation | https://docs.python.org/3/library/sqlite3.html | PSF License | The documented rule that with `check_same_thread=False` the user must serialise writes, and the documented `sqlite3.connect(factory=...)` hook. The locked `Connection`/`Cursor` subclasses are our own code. | `stack/bridge/xl_sqlite.py` |
| dsh-liketavern (Amakurai) | npm `dsh-liketavern` @ 0.6.1 (local copy `runtime/dsh-lab/pkgs`, `src/agent.ts`) | MIT | Hook contract only: `agent/pre-step` returning `{ kind: 'reject' }` ends the turn cleanly before the next step, so his new message is answered first. No code copied. | `stack/dsh-plugins/xl-give-way/index.js` |
| dsh-wechat-bridge-enhanced (jidesann-source) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced | MIT | Approach only (already a source of `xl_host.py`): one host program. No code copied. | `stack/bridge/xl_host.py` (`main`) |
| Letta (letta-ai) | https://github.com/letta-ai/letta @ tag `0.6.0` | Apache-2.0 | Approach only. `letta/system.py` `package_summarize_message_no_summary` ("Note: N prior messages with the user have been hidden from view due to conversation memory constraints…") and `letta/agent.py` memory metadata recompiled every turn ("N previous messages between you and the user are stored in recall memory"): the agent is told, with a count and on every turn, that part of the past is not in view. Here: the `GAP` line under the handoff label (how many turns the old generation had, how many lines were copied) and the `REMIND` line on each of the first turns. Sentences written from scratch in Traditional Chinese; no recall tool is added. | `stack/bridge/xl_rotate.py` (`Rotation`, `take_handoff`) |

Looked at and not used: mem0 (injects retrieved memories into the prompt and says nothing about facts that were not retrieved); OpenClaw memory flush (needs a model turn and files on disk; already noted above).


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Our own `line_ownlife` / `social_feed` scheduler hooks | (this repository) | — | Copied the pattern: `Scheduler.tick` calls a module-level `kick(self, now)` that starts at most one background task, `Scheduler.run`'s `finally` calls `stop()`, and `schedule_host.start` sets the module switch from an environment variable. | `line_schedule.py` (`tick`, `run`), `schedule_host.py` (`start`) |


 No code copied; every project below gave an approach or a number only.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| HumanoidAgents | https://github.com/HumanoidAgents/HumanoidAgents | Apache-2.0 | Approach only: a basic need (here energy) is a rule-based number from hours awake and sleep debt, not a model guess. It is never shown in replies. | `stack/bridge/xl_life.py` |
| Generative Agents (joonspk-research) | https://github.com/joonspk-research/generative_agents | Apache-2.0 | Approach only: a coarse daily plan first, then finer slots; each life entry keeps where it came from. | `stack/bridge/xl_life.py` (table `life_log`) |
| dsh-fish-soul (Britneycode) | https://github.com/Britneycode/dsh-fish-soul | none found (no licence file) | Approach only: a plan is not a fact. Life entries start as `plan` and turn into `done` or `skipped` only when their time has passed. | `stack/bridge/xl_life.py` |
| Project-Dolores (FordCreates) | https://github.com/FordCreates/Project-Dolores | MIT | Approach only: silence is a valid output for a proactive turn (`[SILENT]`); kept as before in the heartbeat. | `stack/bridge/line_heartbeat.py` (unchanged rule, life rules added around it) |
| dsh-fish (mochi-fish) | https://github.com/mochi-fish/dsh-fish | MIT | Same approach as above (silent proactive turn). No new code from it. | — |
| dsh-memory (FuRongJun-1999) | https://github.com/FuRongJun-1999/dsh-memory | MIT | Idea only, not built: mood as two axes that drift back to normal. Our version only lets the mood cause point at a real life entry. Long-term mood is left for later. | `stack/bridge/line_mood.py` |
| MaiWeave (ilworkcn) | https://github.com/ilworkcn/MaiWeave | GPL-3.0 | Idea only, no code: a promise can change her plan, and the change is kept on record. | `stack/bridge/xl_reach.py` (`add_sched`, table `life_sched`) |
| Yuralume | https://github.com/Yuralume/yuralume-core | BUSL-1.1 | Idea only, no code: shared experiences ("we did X together") are never invented; the life log has no "with him" entries. | `stack/bridge/xl_life.py` |
| nala-ai | — (link not kept; nothing of it is in this project) | MIT (as read at the time) | Idea only: a newer entry supersedes an older one; "I'm going to sleep" is understood as a quiet signal. | `stack/bridge/xl_life.py`, `stack/bridge/xl_reach.py` |
| alive-ai (vindepemarte) | https://github.com/vindepemarte/alive-ai | MIT | Idea only: every proactive message is logged with its reason and anchor, and the reason may not repeat the last ones. | `stack/bridge/xl_reach.py` (table `life_reach_log`) |

 The rows above stay as a record of where the ideas came from. She now says when she sleeps through `plan_next` (`xl_life.resting`, `sleep_line`).

Our own: the life log table, the "really?" answer modes, the strict levels for proactive messages, interest stages from liked notes (`xl_interest`), the life spend line. The official dsh-schedule plugin was not available locally; her own promises use our `life_sched` table instead.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-wechat-bridge-enhanced (jidesann-source) | https://github.com/jidesann-source/dsh-wechat-bridge-enhanced | MIT | Looked at again (already a source of `xl_host.py`). No code copied. | `LineWatchdog.ps1` |
| dsh-liketavern (Amakurai) / SillyTavern | npm `dsh-liketavern` @ 0.6.1 (MIT) / https://github.com/SillyTavern/SillyTavern (AGPL-3.0) | MIT / AGPL-3.0 | Looked at for a settings page; not used. | — |
| Windows-MCP (CursorTouch) | https://github.com/CursorTouch/Windows-MCP | MIT (local `windows_mcp-0.8.9.dist-info/METADATA`) | only read the `Screenshot` / `Snapshot` tool definitions (`use_vision`, `save_path`) to decide which calls show the screen. It has no built-in window filter, so it is wrapped, not changed. No code copied. | `stack/bridge/xl_shot.py` (`needs_check`) |
| mcp-proxy (sparfenyuk) | https://github.com/sparfenyuk/mcp-proxy | MIT | Approach only: a stdio MCP proxy that passes newline-delimited JSON-RPC through both ways. No code copied. | `stack/bridge/xl_shot.py` (`run`, `handle_line`) |
| mcp-scan proxy (Invariant Labs, now Snyk agent-scan) | https://github.com/invariantlabs-ai/mcp-scan | Apache-2.0 (per package listings; not checked in the repo) | Approach only: a guard in front of an MCP server that answers a blocked `tools/call` itself, so the server never sees it. No code copied. | `stack/bridge/xl_shot.py` (`Guard`) |
| AlpacaEval (tatsu-lab) | https://github.com/tatsu-lab/alpaca_eval | Apache-2.0 | Approach only: report a win rate against a reference system, ties as 0.5. Used for the pass rule (new arm ≥ 50%, ties half). No code copied. | — |
| Kubernetes dockershim removal | https://github.com/kubernetes/enhancements/tree/master/keps/sig-node/2221-remove-dockershim | Apache-2.0 | Idea only (open-source example of removing the old path after switching backend): the new backend is made the only path in one release, with no switch back; rollback is a version rollback. One commit, with `git revert` as the safety net. No code copied. | — |


Fix round 2: summaries that keep facts and promises. No code copied.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|


 No code copied; the existing `discord_outbox` is reused as is.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| discord.py (Rapptz) | https://github.com/Rapptz/discord.py | MIT | Approach only (already listed above): a send that fails with 5xx or a dropped connection is retried a limited number of times after a wait. Here every Discord-only failure, including "no target yet", goes into the same retry queue. No code copied. | `stack/bridge/line_schedule.py` (`Scheduler.route`, `send_proactive`, `_note_unsent`) |
| dsh-im-humanize (john-walks-slow) | https://github.com/john-walks-slow/dsh-im-humanize | MIT | Approach only (already listed above): outbox retries have a fixed cap, and after the cap the item is kept for inspection instead of dropped. Here that is `discord_outbox` retries, then the Discord hold area. No code copied. | `stack/bridge/discord_outbox.py` (unchanged) |
| Transactional outbox pattern (general) | https://microservices.io/patterns/data/transactional-outbox.html | pattern, no code | Write what must be sent as a row first, delete it only after it was sent. | `discord_outbox.queue` / `flush` (unchanged) |

Looked at and not used: the `ob_outbox` ledger (`line_outbox.py`) records each reply bubble's delivery state and by design never resends an `unknown` row; scheduled notices need the opposite (resend until delivered), so it was not reused for them. Our own: `notify_route.discord_only` / `discord_problem` (reason codes in the log, no content and no IDs), the `訊息收發` light and the grey tunnel light in Discord-only mode, `notify_route.media` / `speak_local` (LOCAL_FILES switched on only inside that call).

 No files copied; formats and rule text are used as written guidance.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| design.md (Google Labs) | https://github.com/google-labs-code/design.md | Apache-2.0 | The DESIGN.md file format: YAML front matter (`colors`, `typography`, `rounded`, `spacing`, `components` with `{path.to.token}` references) followed by the fixed Markdown sections. Their lint tool was not downloaded; our own test checks contrast, references and the page whitelist instead. | `stack/bridge/DESIGN.md`, `stack/bridge/panel_theme.py` (`parse_yaml`, `resolve`), `stack/bridge/tests/test_design_tokens.py` |
| Web Interface Guidelines (Vercel Labs) | https://github.com/vercel-labs/web-interface-guidelines | MIT | Rule content for the Do's and Don'ts: `color-scheme`, visible `:focus-visible` ring, `prefers-reduced-motion`, form fields at least 16px on mobile, live region for toasts, tabular numbers, safe-area insets, hit targets. Rewritten in our own words for this project. | `stack/bridge/DESIGN.md` (Do's and Don'ts), `stack/bridge/panel_theme.py` (`css`) |
| awesome-design-md (VoltAgent) | https://github.com/VoltAgent/awesome-design-md | MIT | Only the shape of two sections: "Responsive Behavior" and "Agent Prompt Guide". Our text is our own; no brand files were used. | `stack/bridge/DESIGN.md` (those two sections) |

Our own: the colour roles and values (brand green `#006C55` kept), the YAML-subset parser (the bridge venv has no PyYAML; the test checks it gives the same result as PyYAML when PyYAML is installed), the generated CSS, the whitelist exceptions table, and the WCAG contrast check (formula from the public WCAG 2.x definition of relative luminance).

 Nothing was downloaded; no code copied. All Windows calls are made through ctypes because the bridge venv has no pywin32 or psutil.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Windows Performance Data Helper (PDH), Microsoft docs | https://learn.microsoft.com/windows/win32/perfctrs/using-the-pdh-functions-to-consume-counter-data | docs, no code | The `GPU Engine(*engtype_3D)\Utilization Percentage` and `GPU Process Memory(*)\Dedicated Usage` counters (the numbers Task Manager shows per process), read with `PdhAddEnglishCounterW` and the two-call `PdhGetFormattedCounterArrayW`; instance names start with `pid_N_`. | `stack/bridge/line_gpu_guard.py` (`WindowsProbes.gpu`) |
| NVIDIA Management Library (NVML) docs | https://docs.nvidia.com/deploy/nvml-api/ | docs, no code | `nvmlInit_v2`, `nvmlDeviceGetHandleByIndex_v2`, `nvmlDeviceGetMemoryInfo` from the `nvml.dll` that ships with the driver, for free VRAM on the whole card. | `stack/bridge/line_gpu_guard.py` (`WindowsProbes.nvml`) |
| BOINC client (`exclusive_gpu_app`) | https://github.com/BOINC/boinc | LGPL-3.0 | Approach only: a list of programs that, while running, make the background job give up the GPU, and a wait after they exit before using it again. Here that is `gpu_game_list` plus `gpu_cooldown_min`. No code copied. | `stack/bridge/line_gpu_guard.py` (`Guard.decide`, `Guard.tick`) |
| `SHQueryUserNotificationState`, Microsoft docs | https://learn.microsoft.com/windows/win32/api/shellapi/nf-shellapi-shqueryusernotificationstate | docs, no code | Full-screen detection; reused through our own `line_pet_presence._fullscreen` (no window titles are read). | `stack/bridge/line_gpu_guard.py` (`WindowsProbes.foreground`) |

Our own: the hysteresis rules (enter at once, leave after a quiet period, 3D use must last `gpu_3d_hold_s`), "both probes missing counts as busy", excluding our own process tree and adding our own VRAM back, the three-state flag files and the auto state file with a staleness limit (`line_gpu_flag`), the deferral hooks for large re-embeds, and the `buddy_gaming.flag` file.
 No code copied; every project below gave an approach or a number only.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| AstrBot (AstrBotDevs) | https://github.com/AstrBotDevs/AstrBot | AGPL-3.0 (learn only) | Approach only: each reply rolls a TTS trigger probability, and when synthesis fails the text goes out alone. Here the roll is the last check and only chat-type proactive messages roll. Nothing copied. | `stack/bridge/proactive_voice.py` (`decide`, `attach`) |
| dafeiyu (minedalang) | https://github.com/minedalang/dafeiyu | MIT (learn only) | Approach only: the pet's own speaking features default off, a fullscreen foreground counts as do-not-disturb, nothing is queued to be spoken later. Here fullscreen or the gaming flag means no voice, and the pet only speaks after he spoke first. | `proactive_voice.gaming`, `line_pet_n1conf.GLOBAL_PINNED` |
| dsh-fish (mochi-fish) | https://github.com/mochi-fish/dsh-fish | MIT (learn only) | Approach only: proactive messages have a per-day cap and a cooldown. | `proactive_voice.decide` (daily cap) |
| dsh-dafeiyu-life (minedalang) | https://github.com/minedalang/dsh-dafeiyu-life | MIT (learn only) | Approach only: self-started chat only in daytime hours, a small daily cap, no retry when the outcome is unknown. | `proactive_voice.in_hours`, `attach` (no voice retry) |
| big-blue-fish-desktop-pet (Bai-Cute) | https://github.com/Bai-Cute/big-blue-fish-desktop-pet | Apache-2.0 in the version we read (learn only); later versions are MIT + NO CLAUDE License, see the first table | Checked only: its proactive messages are text bubbles, its voice class is an empty placeholder, the pet hides on fullscreen. Supports keeping pet bubbles text-only. Nothing copied. | (none) |

Our own: the `proactive_voice_log` table (outcome only, no text), the order of checks, counting a voice only when the Discord message carrying it was sent, and pinning the desk pet program's (dsh-pet) own four voice switches and its notifications off.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Humanizer-zh (op7418, Copyright (c) 2026 歸藏) | https://github.com/op7418/Humanizer-zh | MIT | Categories and judging rules only (fake "not X but Y" contrast, repeated openers, AI buzzwords, customer-service tone, "進行＋verb", stock endings). Example phrases and word lists are our own Taiwanese chat versions. | `stack/bridge/xl_aitone.py` (`KINDS`, `NOT_BUT`, `WRITTEN`, `OFFER`, `detect`) |
| shuorenhua (MrGeDiao) | https://github.com/MrGeDiao/shuorenhua | MIT | The "over-catching / psychological-verdict tone" class and its idea of protected spans (quotes, code, URLs are never touched). The phrases are our own Taiwanese chat versions; no word list copied. | `stack/bridge/xl_aitone.py` (`OVERCATCH`, `plain` skips code / quotes / URLs) |
| OpenCC TWPhrases (BYVoid) | already listed above | Apache-2.0 | The mainland→Taiwan phrase table is read to find mainland terms (only entries that differ, 2+ characters). | `stack/bridge/xl_aitone.py` (`cn_terms`) |
| qu-ai-wei (LifelongLazyLearner) | https://github.com/LifelongLazyLearner/qu-ai-wei | MIT | Looked at, not used: it rewrites long simplified-Chinese articles; our replies are short chats. | — |
| humanize (1anthanum) | https://github.com/1anthanum/humanize | MIT | Looked at, not used: English rule list; the rule-plus-reason format matched what we already do. | — |
| voidborne-d's de-AI tool | (URL not kept in the local notes) | non-commercial | Not read into ours because of the licence. | — |
| lieflat-less-ai-tone | several forks on GitHub with this name | (not checked per fork) | Read the description only, as a check that "remove end-of-sentence periods, keep replies short when he is short" is a common chat rule. No code. | — |
| SillyTavern | https://github.com/SillyTavern/SillyTavern | AGPL-3.0 | Approach only, no code: `messageFormatting` removes `<character name>:` at the start of every line of a reply, with the name taken from the character card. Here the names come from the persona file, and the strip also covers full-width colons, spaces, bold and bracketed names, and skips code blocks. | `stack/bridge/xl_finish.py` (`persona_names`, `strip_name_prefix`) |

Our own: the old-path prefix rule (`line_reachout.clean`) was the starting point; the persona name parsing is our own.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| hikari (hikari-py) | https://github.com/hikari-py/hikari | MIT | Approach only: read `session_start_limit` from `GET /gateway/bot` before starting a session instead of keeping our own count (`hikari/impl/gateway_bot.py` `start()`). Hikari raises when too few are left; we wait until `reset_after` instead. No code copied. | `stack/bridge/discord_gateway.py` (`identify_guard`) |
| @discordjs/ws (discord.js) | https://github.com/discordjs/discord.js/tree/main/packages/ws | Apache-2.0 | Approach only: compare `session_start_limit.remaining` with the sessions about to start and use fresh `/gateway/bot` data (`WebSocketManager.connect`). No code copied. | `stack/bridge/discord_gateway.py` (`identify_guard`) |
| discord.py (Rapptz) | https://github.com/Rapptz/discord.py | MIT | reconnect backoff with jitter and RESUME-first stay the library's own (`Client.connect`, `ExponentialBackoff`); we only wrap the documented `before_identify_hook` and keep its 5 s wait. No code copied. | `stack/bridge/discord_gateway.py` (`build_client`) |

 Libraries are installed in the bridge venv (`runtime/phone/.venv`), not vendored.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| trafilatura (adbar) | https://github.com/adbar/trafilatura | Apache-2.0 | Library call `trafilatura.extract` for the main text of a page (tables kept, comments dropped). The old whole-page parser is used only when it is missing, errors, or returns nothing. | `stack/bridge/webread_mcp.py` (`main_text`, `html_to_text`), `stack/bridge/web_boost.py` (`page_info`), `stack/bridge/app_links.py` (`look`: `extract_metadata` for the title, description, site name and picture of a link card) |
| htmldate (adbar) | https://github.com/adbar/htmldate | Apache-2.0 | Library call `find_date` (installed with trafilatura), only when meta / `<time>` / JSON-LD give no publish date. | `stack/bridge/web_boost.py` (`_page_date`) |
| charset_normalizer (jawah) | https://github.com/jawah/charset_normalizer | MIT | Library call `from_bytes(...).best()` to guess the encoding of a page with no charset label that is not valid UTF-8. | `stack/bridge/webread_mcp.py` (`_guess`, `decode_html`) |
| WHATWG Encoding Standard | https://encoding.spec.whatwg.org/ | CC-BY-4.0 | The label-table idea: `gb2312`/`gbk` decode as GB18030, `big5` as Big5-HKSCS, `iso-8859-1`/`ascii` as windows-1252. Only the labels we meet are mapped. | `stack/bridge/webread_mcp.py` (`_WHATWG`) |
| jieba (fxsjy) | https://github.com/fxsjy/jieba | MIT | Library `jieba.Tokenizer` with the traditional-Chinese big dictionary `dict.txt.big` from the same repo (MIT), loaded into a private tokenizer. | `stack/bridge/zh_words.py`, `stack/bridge/line_memory.py` (`memory_words`, `relevant_memories`), `stack/bridge/line_context.py` (`boundary_words`) |

Our own: gluing runs of single characters the dictionary does not know (涼麵, 麻糬) back into one word, the modal-first rule (想學 also gives 學), the IDF-weighted word overlap for picking old memories, the decode order (BOM, header, meta, strict UTF-8, guess, cp950) and the bad-byte threshold.

## Runtime-only packages
- pytest-xdist 3.9.0 — MIT — https://github.com/pytest-dev/pytest-xdist (test runner only; trafilatura and jieba are listed in the table above)

## Memory and scheduling without the old web UI

Background and quick model calls go straight to the provider instead of through Open WebUI; the bridge starts its feature host without Open WebUI. No new dependency (httpx was already used).

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Anthropic Messages API (official docs) | https://docs.anthropic.com/en/api/messages | API docs (no code copied) | Request/response shape: `system` blocks, `x-api-key` + `anthropic-version` headers, `cache_control`, `output_config.effort`, usage fields; `GET /v1/models/{id}` for effort levels. | `stack/bridge/xl_quick.py` (`anthropic_payload`, `anthropic_reply`, `Direct`) |
| Our own `stack/haiku_effort_pipe.py` | (this repo) | same as repo | Ported its native payload and reply conversion (system hoist, images, cache TTL rule, stop_reason map, usage incl. cache tokens) so the bridge no longer needs the Open WebUI pipe for these calls. | `stack/bridge/xl_quick.py` |
| httpx (encode) | https://github.com/encode/httpx | BSD-3-Clause | `AsyncClient` for the direct calls; `MockTransport` in tests; `TransportError` as the base of `OfflineError` so existing "Open WebUI down" handlers apply. | `stack/bridge/xl_quick.py`, `stack/bridge/xl_base.py`, `stack/bridge/tests/test_owuidep_w1w2.py` |
| Null Object pattern | https://en.wikipedia.org/wiki/Null_object_pattern | CC-BY-SA-4.0 (idea only) | `xl_base.Host` answers the few local paths itself and refuses the retired Open WebUI ones (was `xl_offline.Offline`). | `stack/bridge/xl_base.py` |
 Approach only, no code copied.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Graphiti (getzep), relationship notes | https://github.com/getzep/graphiti | Apache-2.0 | Approach only: a corrected fact gets `invalid_at` and stays readable; the new text is a new row linked by `superseded_by`. | `stack/bridge/xl_bond.py` (`fix`, `retract`) |
| mem0 (mem0ai), relationship notes | https://github.com/mem0ai/mem0 | Apache-2.0 | Approach only: every add/update/delete is a history event; ours go into the `self_change_log` ledger. | `stack/bridge/xl_bond.py`, `stack/bridge/xl_links.py` |
| Letta (letta-ai), relationship notes | https://github.com/letta-ai/letta | Apache-2.0 | Approach only: separate core-memory blocks for the persona and for the human, edited by the agent with tools. Ours: an "us" zone and a "him" zone, with `bond_note`/`bond_fix`/`bond_list`. | `stack/bridge/xl_bond.py`, `stack/bridge/mylog_mcp.py` |
| A-MEM (agiresearch) | https://github.com/agiresearch/A-mem | MIT | Approach only: the model links new notes to related old notes. Ours: a nightly pass where she links her recent events and the reason is kept in her own words. | `stack/bridge/xl_links.py` |

 Approach only, no code copied.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| UAR, "Unified Active Retrieval" (paper, arXiv 2406.12534) | https://arxiv.org/abs/2406.12534 | paper (idea only) | Several signals together decide whether retrieval is needed. Ours: a small logistic over the ranking, the meaning score, the shared words and her own rating; weights fitted locally by `stack/evals/recall_find_eval.py`. | `stack/bridge/xl_recall_rank.py`, `stack/bridge/assets/recall_weights.json` |
| PrefEval (paper, arXiv 2502.09597) | https://arxiv.org/abs/2502.09597 | paper (idea only) | A stated preference is re-stated in context every turn, not only once. Ours: 「他說過 X 別提」 goes into every owner turn and the idle wake. | `stack/bridge/xl_host.py` (`_hush_lead`), `stack/bridge/xl_idle.py` (`_hush_lines`), `stack/bridge/line_cooldown.py` (`facts`) |
| Self-RAG (paper, arXiv 2310.11511) | https://arxiv.org/abs/2310.11511 | paper (idea only) | Checked, not used directly (needs a trained reflection-token model); kept the idea that retrieve-or-not is decided per query. | — |
| Adaptive-RAG (paper, arXiv 2403.14403) | https://arxiv.org/abs/2403.14403 | paper (idea only) | Checked, not used directly (it routes by query complexity, not casual vs. recall). | — |

 Nothing installed or downloaded.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| gitleaks (gitleaks) | https://github.com/gitleaks/gitleaks | MIT | Secret rules from `config/gitleaks.toml` rewritten as Python regexes: anthropic, openai-style `sk-`, github (`gh[pousr]_`, `github_pat_`), slack `xox?-`, aws access key id, gcp `AIza`, huggingface `hf_`, private-key block, jwt, bearer. Discord bot token, panel key, DPAPI prefix and the Tavily/mem0 prefixes are our own additions. | `stack/bridge/xl_redact.py` (`_FORMAT_RULES`) |
| mem0 plugin `lib/redact.js` | (already used by `xl_mem_server`; ships with the DSH mem0 plugin) | MIT | "label + value" rules (authorization header, URL password, `password=`, 密碼是…) moved from `xl_mem_server.SECRET_PATTERNS` into the shared module; the value must start with ASCII so 「密碼是什麼」 is left alone. | `stack/bridge/xl_redact.py` (`_LABELED_RULES`) |
| Anthropic Python SDK (anthropics/anthropic-sdk-python) | https://github.com/anthropics/anthropic-sdk-python | Apache-2.0 | Retry rules copied from `src/anthropic/_base_client.py` (`_should_retry`, `_calculate_retry_timeout`): retry 408/409/429/5xx, max 2 retries, 0.5 s initial, 8 s cap, jitter ×(1−0.25·rand), honour `retry-after`/`retry-after-ms` up to 60 s. Not installed. | `stack/bridge/xl_errors.py` (`retryable`, `retry_after`, `backoff`) |
| openai-python (openai) | https://github.com/openai/openai-python | Apache-2.0 (Copyright 2026 OpenAI) | Looked at for comparison only, not adopted, nothing copied, not installed for this. | `stack/bridge/xl_quick.py` (mentioned in the header) |
| tenacity (jd/tenacity) | https://github.com/jd/tenacity | Apache-2.0 | Idea only: stop after N tries + exponential wait with cap and jitter (`wait_random_exponential`), around one async call. Not installed. | `stack/bridge/xl_quick.py` (`Direct.send`), `stack/bridge/xl_guard.py` (`_main`) |
| APScheduler 3.x (agronholm) | https://github.com/agronholm/apscheduler | MIT | Approach only, framework not changed: `max_instances=1` + `coalesce` (a job still running is not started again; missed runs collapse into one) and `misfire_grace_time` (a run later than the grace is skipped with a log line). Not installed. | `stack/bridge/line_schedule.py` (`Lanes`, `Scheduler.job`), `stack/bridge/line_care.py` (`Care._job`) |
| discord.py 2.7.1 (Rapptz) | https://github.com/Rapptz/discord.py | MIT | Approach from `discord/http.py` (`Route.key` + `major_parameters`, `Ratelimit.update`, `_bucket_hashes`, global 429): one bucket per method + path template + channel, read `X-RateLimit-Remaining` / `Reset-After` / `Bucket`, wait before sending when a bucket is empty, every request waits on a global 429. Its `HTTPClient` is not used directly (aiohttp + its own login; our sends, nonce and tests are httpx). No code copied. | `stack/bridge/transport.py` (`DiscordRateLimits`, `DiscordTransport.request`) |
| AWS Architecture Blog, "Exponential Backoff And Jitter" | https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/ | article (idea only) | "Full jitter": sleep = random(0, min(cap, base·2^n)) for Discord 5xx / connect retries. | `stack/bridge/transport.py` (`DiscordTransport.backoff`) |
| LINE Messaging API, retry key (official docs) | https://developers.line.biz/en/docs/messaging-api/retrying-api-request/ | API docs (no code copied) | `X-Line-Retry-Key`: the same key on a resend returns 409 when the first request was accepted. Reminders and morning reports now use a key fixed per occurrence (uuid5), so a resend after a shutdown mid-send is not a second message. | `stack/bridge/line_schedule.py` (`PUSH_KEY`, `push_key`, `Scheduler.push`) |
| DSH Go (ccch1mneyyy), read-aloud cleanup | https://github.com/ccch1mneyyy/dsh-Go (commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356) | AGPL-3.0 | Code ported to Python and changed: `_fence`, `_tableRow` and `_rule` from `app/lib/speech/speech_out.dart`. Ours only drops real Markdown tables (with a delimiter row, or two or more `\|...\|` rows) and fences followed by a newline, so "A\|B" and `` `pip` `` are still read. | `stack/bridge/line_voice.py` (`drop_tables_and_code`) |
| DSH Go, speech chunker | same commit | AGPL-3.0 | Code ported to Python and changed: `SpeechChunker` from `app/lib/speech/speech_out.dart`, plus its play-ahead queue as an approach (prepare two pieces ahead, skip a failed piece, cancel the rest on stop). Ours keeps short replies whole and never cuts inside numbers or brackets. | `stack/bridge/line_desk_voice.py` (`speech_chunks`, `_read_aloud`) |
| DSH Go, level gate and turn pause | same commit | AGPL-3.0 | Approach only, no code: a noise floor that follows the room and a lower threshold while he is speaking (`SpeechGate.kt`); the call screen keeps the microphone open so words after a pause are not lost (`voice_call.dart`). | `stack/bridge/line_desk_audio.py` (`Endpointer`, `listen`), `stack/bridge/line_desk_voice.py` (`_listen`) |
| llmcord (jakobdylanc) | https://github.com/jakobdylanc/llmcord | MIT, Copyright (c) 2024 jakobdylanc | Code adapted (commit `706d217ebc7e670889705ec648990989ed1516b7`, `llmcord.py`): read `message.reference` from the cached copy first, `channel.fetch_message` when it is not in hand, and treat NotFound / HTTPException as "cannot be read". | `stack/bridge/discord_human.py` (`read_quote`) |
| dsh-discord-cyberfriend (puffdog-git) | https://github.com/puffdog-git/dsh-discord-cyberfriend | MIT, Copyright (c) 2026 puffdog-git | Code adapted from JavaScript to Python (commit `8c452aff`): `src/reactions.js` (strip U+FE0F before comparing, +1 / -1 reaction record, ignore our own reactions), `src/persona.js` (hidden control tags taken out before sending, split on spaces, no duplicates), `src/turn-coordinator.js` (a line he adds before anything was sent joins the same turn; a turn that already acted is left alone). | `stack/bridge/discord_human.py` (`note_reaction`, `emoji_name`), `stack/bridge/xl_react.py`, `stack/bridge/xl_rethink.py` |
| dsh-discord (aporb) | https://github.com/aporb/dsh-discord | MIT, Copyright (c) 2026 addozhang | Idea only (commit `e4c044ee`), no text copied: tell the model the reader is on a phone-sized chat surface. | `stack/bridge/xl_scene.py` (`SCREENS`) |
| dsh-Go (ccch1mneyyy) | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Code adapted from JavaScript to Python (commit `48586e7a6e8daf715dc8fb3e3f56814ce4a8f54b`): `app/assets/companion/float.js`, the table that maps an agent state (thinking / working / attention / error) to a pet motion. Our motions are the ones the local pet already has. No artwork, characters or prompts taken. Licence text: https://www.gnu.org/licenses/agpl-3.0.txt | `stack/bridge/xl_petstate.py` (`ANIMS`) |
| dsh-discord (addozhang) | https://github.com/addozhang/dsh-discord | MIT, Copyright (c) 2026 addozhang | Approach adapted from TypeScript to Python, written anew: `src/application/reconcile-deliveries.ts` (one bounded lookup for a delivery whose outcome is unknown; present / missing / unknown; unknown is left for the next sweep). Matching recent messages without an id, and sending again only when missing, are ours. | `stack/bridge/discord_confirm.py`, `stack/bridge/discord_outbox.py` (`_settle`) |
| dsh-pet (PC2005-cloud) 0.4.9 | https://github.com/PC2005-cloud/dsh-pet | MIT | Not included in this repo. The script adds our own lines to a locally installed copy (`sprite/input.js`, reversible) and uses one line of it as the anchor. | `stack/bridge/pet_touch_patch.py` |
| MCP servers, `fetch` | https://github.com/modelcontextprotocol/servers/tree/main/src/fetch | MIT, moving to Apache-2.0 (see its LICENSE) | Approach only, written anew: reading a long page in parts with a start position, and telling the model where to continue. | `stack/core-rs/crates/pytext/src/text.rs` (`clip`), `stack/bridge/webread_mcp.py` |

MIT licence text (applies to the MIT projects above): Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions: The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| AstrBot | https://github.com/AstrBotDevs/AstrBot | AGPL-3.0 (licence text: https://www.gnu.org/licenses/agpl-3.0.txt) | The shape of the tool, adapted (commit `ef178c07a147ba069689fe0b0756884a76e53749`, `astrbot/core/astr_agent_runtime/tools/cron_tools.py`, `future_task`): one tool with an action, an edit changes only the fields given, and the answer says the real next time. Our actions, storage and wording are our own. | `stack/bridge/mylog_mcp.py` (`reminder`), `stack/bridge/line_schedule.py` (`remind_tool`) |
| Hermes agent (Nous Research) | https://github.com/NousResearch/hermes-agent | MIT | Approach only, written anew (commit `05c4b8c8030fb4787fdbfdb7714df3bdd7e52973`, `tools/cronjob_tools.py`): look at the list instead of guessing an id, change the one that exists before adding another, and "in N minutes". | same |
| Letta Code | https://github.com/letta-ai/letta-code | Apache-2.0 | Idea only, no code copied (commit `6737777497907cb445db2aec0f0ba1da069e9239`): replacing one exact, unique piece of a memory and leaving the rest (`old`). | `stack/bridge/xl_forget.py` (`_run`), `stack/bridge/mylog_mcp.py` (`memory_change`) |


DSH Go is https://github.com/ccch1mneyyy/dsh-Go, commit `b3922cc8ae6c64860fbfc3e5ea7df68d555b1356`, AGPL-3.0 (licence text: https://www.gnu.org/licenses/agpl-3.0.txt).

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| DSH Go, changed or mistaken | see above | AGPL-3.0 | The two change kinds (`new_current_value`, `correction_of_error`) and the rule that a mistake never becomes "he used to", from `packages/dsh_client/lib/src/companion_memory_rules.dart`. Rewritten in Python; the wording in Traditional Chinese is ours. | `stack/bridge/line_memcheck.py`, `line_memory.py`, `xl_bond.py`, `xl_mind.py`, `mylog_mcp.py`, `stack/bridge/tests/test_postb3_change_kind.py` |
| DSH Go, topic wishes | see above | AGPL-3.0 | The sentence kinds "mention it less", "we can talk about it again", "moved, no date yet" (`parseMemoryControl`) and the check for hypothetical, script and quoted words (`_nonLiteralControl`) from `packages/dsh_client/lib/src/companion_memory_rules.dart`, rewritten in Python with wider Traditional Chinese patterns. "Mention it less" is only a line she can see here; it hides nothing and lowers no score. | `stack/bridge/line_topics.py`, `stack/bridge/tests/test_postb3_topics.py` |
| DSH Go, "forget X" | see above | AGPL-3.0 | The rule that only a single match is touched (`_matchesControlTarget`) from `packages/dsh_client/lib/src/companion_memory_rules.dart`, rewritten in Python for Traditional Chinese. Matching uses our own word splitting; the memory is archived and can be restored, never deleted. | `stack/bridge/xl_forget.py`, `stack/bridge/tests/test_postb3_forget.py` |
| beads (steveyegge) | https://github.com/steveyegge/beads | MIT | Idea only, no code copied: every open item is shown with its id, state and last note, and a list command shows all of them. | `stack/bridge/xl_idle.py` (`mind_line`), `stack/bridge/mylog_mcp.py` (`_mind_list`) |
| Voyager (MineDojo) | https://github.com/MineDojo/Voyager | MIT | Idea only, no code copied: what was already done and how far it got is part of the facts given at the start of each round. | `stack/bridge/xl_idle.py` (`_mind_lines`, `last_doing`) |
| LiteLLM (BerriAI; outside `enterprise/`) | https://github.com/BerriAI/litellm | MIT | Idea only, no code copied: project spend to the end of the month from the daily average so far. Compared with Google Cloud Billing forecasted-spend thresholds and AWS Budgets actions (docs only). | `stack/bridge/line_spend.py` (`month_projection`) |
| pybreaker | https://github.com/danielfm/pybreaker | BSD-3-Clause | Idea only, no code copied: count failures in a row, stay open for a while, then let one trial call decide. Compared with LiteLLM router cooldowns (MIT) and Polly (docs only). | `stack/bridge/xl_guard.py` (`note_fallback`, `BUSY_*`) |
| Generative Agents (joonspk-research) | https://github.com/joonspk-research/generative_agents | Apache-2.0 | Approach only: the weekly note and month chapter reflect on the character's own memory stream (her own diary and what she did), not on a third-party summary of the chat. No code copied. | `stack/bridge/line_nightly.py`, `stack/bridge/line_month.py` (`sources`) |
| ParallelChange / StranglerFigApplication (Martin Fowler) | https://martinfowler.com/bliki/ParallelChange.html | article | Approach only: readers accept both diaries first, then the old nightly writer is removed, old rows stay. No text copied. | `stack/bridge/line_nightly.py` (`diary_rows`) |


All DSH Go rows: https://github.com/ccch1mneyyy/dsh-Go, commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356. No artwork, characters or built-in lines taken.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| DSH Go, states on the pet | above | AGPL-3.0 | Code adapted from JavaScript to Python: the attention (just finished) and waking rows of the state table in `app/assets/companion/float.js`. The motions are the ones our local pet already has. | `stack/bridge/xl_petstate.py`, `stack/bridge/line_pet_worker.py` (`wake_up`) |
| DSH Go, lines for a touch | above | AGPL-3.0 | Code ported from Dart to Python and changed: `app/lib/companion/companion_lines.dart` (the moment table, the prompt that asks for the lines in her own persona, the persona fingerprint so they are written once, the JSON parser). Left out: the closeness score and its extra lines, the room objects, the built-in default lines. Added: drag and throw. | `stack/bridge/pet_lines.py` |
| DSH Go, where and how she was touched | above | AGPL-3.0 | Approach from the `touch` events in `app/assets/companion/stage.js` (zone + kind). | `stack/bridge/pet_touch.py` |
| dsh-pet (PC2005-cloud) 0.4.9 | https://github.com/PC2005-cloud/dsh-pet | MIT | Not included in this repo. The script now also adds our lines where a drag or a throw ends (`sprite/input.js`, reversible). | `stack/bridge/pet_touch_patch.py` |
| DSH Go, half marks and motion names | above | AGPL-3.0 | Code ported from Dart to Python and changed to our marks and to Traditional Chinese: `_partialMark` in `app/lib/companion/companion_reply.dart` (a mark still arriving is held back) and `companionMoveLabel`, `_switchLike`, `_idleLike`, `_wordLike`, `_distinct`, `most` in `app/lib/companion/companion_moves.dart` (readable names for motions we have not listed). The fixed word list is not taken. | `stack/bridge/line_pet_act.py` |
| DSH Go, answering on the bubble | above | AGPL-3.0 | Code ported from Kotlin to Python and JavaScript and changed: `PetAsk` and `BubbleAction` in `app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/pet/OverlayPolicy.kt` (the text and choice limits; which buttons a bubble may carry; no approve button unless all the text is shown), and the approach of `ResultSilence.kt` beside it (no sound when the bubble is already in view). Changed: whether all the text is shown is measured on the drawn bubble; approvals stay in our own one-time list. | `stack/bridge/pet_ask.py`, `stack/bridge/pet_bubble_patch.py`, `stack/bridge/xl_channel.py` (`_on_pet`) |
| dsh-pet (PC2005-cloud) 0.4.9 | https://github.com/PC2005-cloud/dsh-pet | MIT | Not included in this repo. The script adds our buttons to a speech bubble (`lib/app.js`, `events.js`, `sprite/bubble.js`, reversible). | `stack/bridge/pet_bubble_patch.py` |
| Ollama | https://github.com/ollama/ollama | MIT | Approach only, no code: `server/sched.go`, the idle clock starts when the last request ends, a runner in use is never unloaded, and a request that arrives during unloading waits. | `stack/bridge/dsh_service.py` (`IdleClock`, `reap`) |
| llama-swap | https://github.com/mostlygeek/llama-swap | MIT | Approach only, no code: `ttl` closes a child process after a quiet period and the next request starts it again. | same |
| DSH Go, model sheet | https://github.com/ccch1mneyyy/dsh-Go (commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356) | AGPL-3.0 | Approach only, no code: a model row with its own thinking levels, and the level is kept when the new model has it (`app/lib/ui/chat/model_sheet.dart`). Ours moves to the nearest level instead of the model's default. | `stack/bridge/ob_brain.py`, `line_menu.py`, `line_web_panel.py`, `line_control_page.py` |
| DeepSeek Harness | https://github.com/deepseek-ai/deepseek-harness | MIT | Used as is, through its patch files: `model.compat` (`forceAdaptiveThinking`, `supportsTemperature`) for a model its catalogue does not list yet. No code copied. | `stack/bridge/dsh_service.py` (`build_ob_patch`), `ob_brain.py` (`MODELS`) |
| SillyTavern, World Info | https://github.com/SillyTavern/SillyTavern | AGPL-3.0 | Approach only, no code: a note goes into the context when it is relevant, not every turn. | `stack/bridge/xl_notes.py` |
| dsh-world | https://github.com/chenkezhen480/dsh-world (commit ff13aea6) | MIT, Copyright (c) 2026 ckz | Approach, rewritten in Python: `plan_next` (one next time plus a note to herself, a newer plan replaces the older one), the question at the end of a wake when no time was set, and the note shown at the next wake (`packages/core/src/life/{tools,alarm,alarmTurn}.ts`, `templates/alarm.md`). | `stack/bridge/xl_idle.py` (`set_plan`, `plan_line`, `ask_facts`), `line_idle.py` (`_ask_plan`), `mylog_mcp.py` (`plan_next`) |
| dsh-fish | https://github.com/mochi-fish/dsh-fish (commit e58ad035) | MIT | Approach, no text copied: a failed round is not counted as a quiet one and is tried again later (`lib/proactive.js`). | `stack/bridge/line_idle.py` (`_push_back`, `_retry_later`), `xl_idle.py` (`fail_wake`) |
| dsh-own-time | https://github.com/MioAkiyamaQAQ/dsh-own-time (commit f73d60a6) | MIT | Approach, own wording: the idle text opens with reasons of her own, and "nothing is fine too" is said once (`prompt/pulse-prompt.md`). | `stack/persona-idle-addendum.md`, `xl_idle.py` (`wake_prompt`) |
| Deepseek-Harness-Humanity | https://github.com/Thr33H/Deepseek-Harness-Humanity | MIT | Approach only: counts are not put in front of her every time. | `stack/bridge/xl_idle.py` (`wake_facts`, `more_facts`) |
| LobeHub, PR 13933 | https://github.com/lobehub/lobehub/pull/13933 (merge commit 568389d43f3ec0f004669d6e7788e01f80774769) | LobeHub Community License (Apache-2.0 with conditions on commercial derivatives) | Idea only, no code or text copied: rewriting the whole document and changing one piece are two separate actions, the small one is the normal way, "not found" and "more than one match" are answers she can act on, and a failure never turns into a rewrite. | `stack/bridge/xl_persona.py` (`edit_sentence`, `add_sentence`), `stack/bridge/mylog_mcp.py` (`who_i_am`) |
| Letta | https://github.com/letta-ai/letta | Apache-2.0 | Idea only, no code copied: replace one exact, unique piece of a memory block and leave the rest. | same |
| AstrBot | https://github.com/AstrBotDevs/AstrBot | AGPL-3.0 | The shape already used by `reminder` (see above), extended by us to prices. | `stack/bridge/line_care.py` (`alert_tool`) |
| Hermes Agent | https://github.com/NousResearch/hermes-agent | MIT | Idea only, no code or text copied: a chat reply counts as approval only when the whole message is an approval word and something is waiting, and it then goes through the existing approve path (`gateway/run_busy.py`). | `stack/bridge/line_authz.py` (`is_assent`, `take_assent`) |
| Send2Trash | https://github.com/arsenetar/send2trash (commit a0b16254fdb56d3df7363f52ea47f345e7a25ebd) | BSD-3-Clause, Copyright (c) 2017 Virgil Dupras (full text below) | The Windows path of `send2trash/win/modern.py`: `IFileOperation` with the recycle flags and a progress sink. Ported from pywin32/comtypes to ctypes. Added by us: `FOF_WANTNUKEWARNING`, a separate hidden desktop that is closed as soon as Windows tries to ask, and a check that the item really is in the bin. | `stack/bridge/xl_trash_win.py` |

```text
Copyright (c) 2017, Virgil Dupras
All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

    * Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
    * Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
    * Neither the name of Hardcoded Software Inc. nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## Her ledger

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Generative Agents (joonspk-research) | https://github.com/joonspk-research/generative_agents | Apache-2.0 | Approach only: one stream for everything she hears, sees, thinks and does, with thoughts pointing at the rows they came from. Its recency decay is not used. | `stack/bridge/her_log.py` |
| Graphiti (getzep) | https://github.com/getzep/graphiti | Apache-2.0 | Approach only: `valid_from` / `valid_to`, and a new row supersedes an old one that stays readable. No graph database. | `stack/bridge/her_log.py` |
| DSH Go (dsh_remote), commit b3922cc8 | https://github.com/ccch1mneyyy/dsh-go (packages/dsh_remote/lib/src/gateway/pair_link.dart) | AGPL-3.0 | Pairing link copied and translated to Python: the five fields, canonical base64url check, 32-byte key check. Changed: `k` is a one-time pairing key, not a public key. | `stack/bridge/app_crypto.py` |
| jwcrypto 1.6.4 | https://github.com/latchset/jwcrypto | LGPL-3.0-or-later | Package, unmodified: JWE seal and open. | `stack/bridge/app_crypto.py` |
| cryptography 51.0.1 | https://github.com/pyca/cryptography | Apache-2.0 OR BSD-3-Clause | Package, needed by jwcrypto. | — |
| cffi 2.1.1 | https://github.com/python-cffi/cffi | MIT-0 | Package, needed by cryptography. | — |
| pycparser 3.12 | https://github.com/eliben/pycparser | BSD-3-Clause | Package, needed by cffi. | — |
| segno 1.6.6 | https://github.com/heuer/segno | BSD-3-Clause | Package, unmodified: QR codes on the local pairing page. | `stack/bridge/app_gateway.py` |
| Matrix client-server spec, `/sync` | https://spec.matrix.org/latest/client-server-api/#syncing | Apache-2.0 | Approach only: since/next_batch/limited/timeout. No code copied. | `stack/bridge/app_inbox.py`, `stack/bridge/app_gateway.py` |
| cloudflared | https://github.com/cloudflare/cloudflared | Apache-2.0 | Separate program already installed; its metrics endpoints `/quicktunnel` and `/ready` are read. No code copied. | `stack/bridge/app_tunnel.py` |
| DSH Go (dsh_ui_model.dart), commit da15c4d81 | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | The shape of a card (title, sections of text and buttons) follows its generic card model; written in Python from our own card reader. | `stack/bridge/app_cards.py`, `stack/bridge/APP1_PROTOCOL.md` |
| imagesize (`imagesize_py`) | https://github.com/shibukawa/imagesize_py | MIT (Copyright Yoshiki Shibukawa) | Reading a picture's width and height from its header, cut down to the four formats she keeps (PNG, GIF, WebP, JPEG). | `stack/bridge/app_ours.py` (`picture_size`) |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied: the three starter lines `companionStarterDay`, `companionStarterPlan`, `companionStarterTale` (`app/lib/l10n/app_zh.arb`), changed to Traditional Chinese; the stage's mood names (`app/assets/companion/stage.js`); the late-night hours and the 15 minutes from `companion_late_use.dart`, rewritten in Python as a plain fact without its fixed greeting. Approach only: renaming a motion and switching it off (`companion_moves.dart`). No artwork, characters, closeness score or built-in lines. | `stack/bridge/app_stage.py`, `app_room.py`, `app_facts.py`, `app_moves.py`, `APP1_PROTOCOL.md` |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Rewritten in Python from its rules: line alignment, both line numbers and both quotes for every difference, spacing counted apart (`compare-drafts-content.js`); a receipt value is either checked or marked unchecked, exact decimal sums, a five-part xlsx read back cell by cell (`receipt-content.js`, `receipt-workbook.js`). Approach only: notes to to-dos (`notes-to-todos.js`), the sections and actions of the tasks page (`companion_tasks_page.dart`), what a postcard and its mailbox show: date, where from, words, one picture (`postcard.dart`, `porch_page.dart`). Not taken: its task runner, model calls, PDF reader, visits between devices and anything that goes online. | `stack/dsh-skills/compare-drafts/`, `stack/dsh-skills/receipts-to-sheet/`, `stack/dsh-skills/notes-to-todos/`, `stack/bridge/app_tasks.py`, `xl_postcard.py`, `APP1_PROTOCOL.md` |
| Android binary XML (`ResourceTypes.h`, AOSP) | https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/libs/androidfw/include/androidfw/ResourceTypes.h | Apache-2.0 | File format only, to read the version out of our own installer. No code copied. | `stack/bridge/app_files.py` |
| tus resumable upload protocol | https://tus.io/protocols/resumable-upload | MIT | Approach only: parts by number, resume from the missing one, whole-file hash. No code copied. | `stack/bridge/app_files.py`, `stack/bridge/app_store.py` (what he sends: creation, checksum, expiration) |


The app contains AGPL-3.0 code, so the whole app is under AGPL-3.0. Each copied file names its source in the header. The licence texts shown inside the app are in `stack/app/assets/licenses/third_party.txt`.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| DSH Go (ccch1mneyyy), commit `b3922cc8ae6c64860fbfc3e5ea7df68d555b1356` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0; files that carry an `SPDX 2026 CikeSeven / MIT` header keep it (parts come from https://github.com/CikeSeven/phase and PiPilot) | Copied and changed: theme, shared widgets, chat list, input box, bubbles, pairing page, always-on service, notifications, plugin shape. Text converted to Traditional Chinese (Taiwan). Not taken: model calls, memory, reminders, personas, its update and model addresses, community links. | `stack/app/lib/theme/`, `stack/app/lib/common/`, `stack/app/lib/chat/`, `stack/app/lib/pair/pair_page.dart`, `stack/app/android/app/src/main/kotlin/app/buddy/phone/` (`XlAlwaysOnService.kt`, `XlNotification.kt`, `XlLinkPlugin.kt`) |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0; files that carry an `SPDX 2026 CikeSeven / MIT` header keep it | Copied and changed: Markdown and code blocks, table fix, code colours, quote chip, long-press menu, console panel tiles, reply button on notifications, in-app update (resume, hash and signature checks), embedded web page shell with its 127.0.0.1 page server, back handling and address guard. Not taken here: the Live2D stage (listed below), streaming, maths, previews, theme packs, secret masking. | `stack/app/lib/chat/` (`markdown.dart`, `code_block.dart`, `table_syntax.dart`, `quote.dart`, `message_menu.dart`, `console_panel.dart`), `stack/app/lib/theme/highlight_theme.dart`, `stack/app/lib/settings/update_sheet.dart`, `stack/app/lib/web/`, `stack/app/android/app/src/main/kotlin/app/buddy/phone/` (`XlNotification.kt`, `XlReplyReceiver.kt`, `ApkInstaller.kt`, `XlUpdater.kt`, `XlWebPlugin.kt`) |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed: the month grid with bubbles from `visit_calendar.dart`; the search field, result tile and highlighted text from `session_search_page.dart`. Approach only, no code copied: loading older lines while scrolling up (`companion_log.dart`). Not taken: streaks, totals, milestones, missed days, stars, heat map, session folders. | `stack/app/lib/pages/calendar_page.dart`, `stack/app/lib/pages/search_page.dart` |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed: the Live2D stage page (`assets/companion/`: `stage.js`, `scene.js`, `bare.js`, `float.js`, `stage.css`, `index.html`) and its local server; the room's backdrop, appearance sheet, hue slider, water, log, ball, shore and spoken line; device report; home screen widget. An action on a parameter that physics also writes (her arm) is applied after physics, so the wave shows. Her dish, her cushion and her shoes stay above the water, and her hair below the top bar, whatever the screen's height. Text converted to Traditional Chinese (Taiwan). Not taken: bond points, its own lines, packs and pack import, workshop, hive, voice, mood scenes (`aurora`, `sunset`, `forest`, `sakura`), widget sprites. | `stack/app/assets/companion/`, `stack/app/lib/room/`, `stack/app/android/app/src/main/kotlin/app/buddy/phone/` (`XlRoomPlugin.kt`, `XlRoomWidget.kt`), `stack/app/android/app/src/main/res/` (`room_widget*`) |
| Whale girl Live2D model (author Mao绒绒家园, 哔哩哔哩), shipped with DSH Go `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go/releases (inside the installer as `assets/companion/whale-girl.zip`, according to DSH Go's `companion_pack.dart`; the installer was not opened. No download page by the author was found) | Not open source. Its `character.json` says 「经作者授权随 DSH Go 分发」: the author allows it to be distributed with DSH Go. No permission for any other app. | Not included and not licensed for this app: bring a character pack you have the rights to. `build_release.ps1` copies the pack from your local runtime folder; a build without it shows the avatar. | local runtime folder only |
| Live2D Cubism Core for Web | https://www.live2d.com/en/sdk/download/web/ | Live2D Proprietary Software License Agreement (https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html), (C) Live2D Inc. | Draws the model. Unchanged. Not in this repo. Read the agreement again before any release. | local runtime folder only |
| Live2D Cubism Web Framework | https://github.com/Live2D/CubismWebFramework | Live2D Open Software License Agreement (https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html); releasing needs a Cubism SDK Release License for businesses over 10 million JPY a year | Built file `cubism-framework.js` and shaders as shipped by DSH Go. Unchanged. Not in this repo. | local runtime folder only |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed: file card with its icon table, picture grid, "+" key, its panel tiles and the attachment tray (`attachments.dart`, `image_gallery.dart`, `plus_panel.dart`); opening and saving files (`FilesPlugin.kt`, `LegacyDownloads.kt`); shrinking and turning pictures (`ShareImages.kt`, changed so every photo is encoded again and its place, time and phone model are left out); receiving shares from other apps (`ShareActivity.kt`, `SharePlugin.kt`, `ShareNames.kt`). Not taken: previews, output folders, generation labels, desktop paste. | `stack/app/lib/chat/` (`files.dart`, `image_gallery.dart`, `attach.dart`), `stack/app/android/app/src/main/kotlin/app/buddy/phone/` (`XlFilesPlugin.kt`, `LegacyDownloads.kt`, `XlImages.kt`, `XlIncoming.kt`, `ShareActivity.kt`) |
| DSH Go (ccch1mneyyy), commit `da15c4d81` | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed: the postcard's paper, stamp, postmark and dashed rule (`companion/social/social_glyphs.dart`, `porch_style.dart`, `postcard.dart`); visits, neighbours, invites, gifts and everything that goes online are left out. | `stack/app/lib/pages/postcard_paper.dart`, `stack/app/lib/pages/postcards_page.dart` |
| DSH Go (ccch1mneyyy), commit `da15c4d81`, the pixel girl in the chat | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed: the pet pack, its sheets, the state it plays and the sprite (`app/lib/pets/`, `app/lib/ui/pets/pet_sprite.dart`). One fixed girl; choosing, buying and importing pets are left out. How loud a voice is and how far her mouth opens for it follows `companion_voice_source.dart`. | `stack/app/lib/pet/`, `stack/app/android/app/src/main/kotlin/app/buddy/phone/XlLoudness.kt` |
| DSH Go (ccch1mneyyy), commit `da15c4d81`, her over other apps | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed from `pet/` (`EdgePeek`, `EdgeSnap`, `FrameClock`, `OverlaySurface`, `OverlayViews`, `OverlayPolicy`, `PetFrames`, `PetMenuView`, `PetPack`, `PetSprites`, `PetView`, `PetWheelGeometry`, `CompanionTalk`, `PetOverlay`) and `companion/CompanionAssistant.kt`. Her words come from the PC and go out through the one link the app already has; no model, account, statistics, update check or speech recognition is in the copied files (checked). The talk measures the keyboard after layout. The page text leaves out password and typing fields and is off until he turns it on. | `stack/app/android/app/src/main/kotlin/app/buddy/phone/pet/`, `XlAssistant.kt` |
| Material Symbols, Google | https://github.com/google/material-design-icons | Apache-2.0 | `arrow_upward_rounded`, tinted in code. | `stack/app/android/app/src/main/res/drawable/ic_pet_send.xml` |
| DSH Go (ccch1mneyyy), commit `da15c4d81`, the whale island | https://github.com/ccch1mneyyy/dsh-Go (`app/assets/whale_island/index.html`) | AGPL-3.0 | Copied and changed by our own script `stack/app/tool/make_island.py`: numbers, plaque, star, GitHub, letter, hints and its own buttons are gone, words in the room replaced, the cut-out picture follows the side he turned to. The page that shows it follows `whale_island_stage_sheet.dart`. The three `.webp` pictures were rendered from the changed page. Opens no network address (checked by a test). | `stack/app/assets/island/`, `stack/app/lib/room/island.dart` |
| three.js, Copyright 2010-2026 three.js authors | https://github.com/mrdoob/three.js | MIT | Inside `index.html` of the whale island, as DSH Go built it; unchanged. | `stack/app/assets/island/index.html` |
| DSH Go (ccch1mneyyy), commit `da15c4d81`, what the phone tells her | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Copied and changed: the notification listener and its inbox (`companion/NoticeListener.kt`, `companion/NoticeInbox.kt`), the recent-photo list and reading one photo (`media/MediaPlugin.kt`), the calendar query (`phone/CalendarRead.kt`). Ours masks only the digits of a one-time code instead of dropping the notice, and sends to his own computer only. Not taken: `usage/UsagePlugin.kt` (anonymous statistics sent out); which app he used is our own code. None of the copied files opens a connection. | `XlNotices.kt`, `XlPhone.kt` |
| DSH Go (ccch1mneyyy), commit `da15c4d81`, workshop looks | https://github.com/ccch1mneyyy/dsh-Go | AGPL-3.0 | Rewritten in Python from its rules: the catalogue address and fields, withdrawn and blocked versions (`app/lib/workshop/workshop_models.dart`, `workshop_http.dart`), the pack limits (`app/lib/pets/pet_pack_rules.g.dart`). Not taken: submitting, reporting, sign-in, the porch. The computer browses and downloads; the phone never contacts the workshop. | `stack/bridge/app_workshop.py`, `XlLooks.kt`, `lib/pet/looks.dart`, `lib/settings/looks_page.dart` |
| Workshop looks (go.chimneys.ai) | each look's own page, shown in the App with its author and licence | Per look: most are `LicenseRef-Author-Permission` (the author lets people use it from the workshop; not open source), some MIT or CC0 | Downloaded only when he picks one, to his computer and phone. None is shipped in this repository or in the APK. | runtime only (`app-looks`, phone `files/looks`) |
| KayKit: Furniture Bits 1.0 (Kay Lousberg), commit `96d5930a8dbdb363409bbc2d3341718b00e17c9c` | https://github.com/KayKit-Game-Assets/KayKit-Furniture-Bits-1.0 | CC0 1.0 | Furniture models inside `index.html` of the whale island, as DSH Go packed them; unchanged. | `stack/app/assets/island/index.html` |
| DSH Go `whale-girl` art | https://github.com/ccch1mneyyy/dsh-Go/tree/b3922cc8ae6c64860fbfc3e5ea7df68d555b1356/app/assets/pets/whale-girl | All rights reserved by ccch1mneyyy; not covered by the AGPL. Its `ASSETS.md` allows building and running; a modified version must replace the art before it is redistributed. | Avatar, the small girl in the chat and the one over other apps. Not included: the build copies the images from your local runtime folder, and a build without them has no small girl. Original link in the second column. | `stack/app/assets/characters/whale-girl/character.json`, `stack/app/assets/pets/whale-girl/` (only a README is in the repo) |
| ntfy-android (binwiederhier), commit `63fc4c2114e15bb8b069cda166ff2d267a556e09` | https://github.com/binwiederhier/ntfy-android | Apache-2.0 (Copyright Philipp C. Heckel) | Adapted: reconnect loop and back-off steps, service restart and start-on-boot, "a worker checks the service" idea. The public ntfy service is not used. | `stack/app/android/app/src/main/kotlin/app/buddy/phone/XlLink.kt`, `XlAlwaysOnService.kt` |
| Phosphor Icons 2.1.1 (`fish-simple` from core commit `2b75f3ad12b420c9504ef05df8d2564a28f8500e`) | https://github.com/phosphor-icons/core | MIT | Icon outlines in the icon font `DshIcons.ttf` (built by DSH Go) and the app and notification icons (`fish-simple`, fill). | `stack/app/assets/fonts/`, `stack/app/android/app/src/main/res/drawable/` |
| Nimbus JOSE + JWT 10.11.1 | https://bitbucket.org/connect2id/nimbus-jose-jwt | Apache-2.0 | Library: JWE `dir` / `A256GCM`. | `XlProtocol.kt` |
| OkHttp 5.4.0 | https://github.com/square/okhttp | Apache-2.0 | Library: HTTPS client; `mockwebserver3` in tests. | `XlProtocol.kt`, `XlLink.kt`, `FakePc.kt` |
| AndroidX Core 1.18.0, Room 2.8.5, WorkManager 2.12.0 | https://github.com/androidx/androidx | Apache-2.0 | Libraries: notifications, message store, one-off background delivery. | `XlNotification.kt`, `XlStore.kt`, `XlAlwaysOnService.kt` |
| Tink Android 1.24.0 | https://github.com/tink-crypto/tink-java | Apache-2.0 | Library: the pairing key is wrapped by an Android Keystore key. | `XlConfig.kt` |
| Kotlin Coroutines 1.11.0 | https://github.com/Kotlin/kotlinx.coroutines | Apache-2.0 | Library. | `XlLink.kt` |
| mobile_scanner 7.5.1 | https://github.com/juliansteenbakker/mobile_scanner | BSD-3-Clause; uses Google ML Kit under the ML Kit terms (decoding happens on the phone, ML Kit would send usage statistics to Google; our manifest removes its transport, so nothing is sent) | Library: scan the pairing QR code. | `stack/app/lib/pair/pair_page.dart` |
| url_launcher 6.3.3 | https://github.com/flutter/packages | BSD-3-Clause | Library: open links in the browser. | `stack/app/lib/chat/bubbles.dart` |
| flutter_linkify 6.0.0 | https://github.com/Cretezy/flutter_linkify | MIT | Library: make links in messages tappable. | `stack/app/lib/chat/bubbles.dart` |
| gpt_markdown 1.4.2 | https://github.com/Infinitix-LLC/gpt_markdown | BSD-3-Clause | Library: Markdown in her messages, only when the PC marks one as `md`. Pictures from outside are never fetched. | `stack/app/lib/chat/markdown.dart` |
| re_highlight 0.0.3 | https://github.com/reqable/re-highlight | MIT | Library: code colours. | `stack/app/lib/chat/code_block.dart` |
| webview_flutter 4.14.1 | https://github.com/flutter/packages | BSD-3-Clause | Library: the embedded web page. | `stack/app/lib/web/` |
| local_auth 3.0.4 (local_auth_android 2.4.0, AndroidX Biometric) | https://github.com/flutter/packages | BSD-3-Clause; AndroidX Biometric: Apache-2.0 | Library: fingerprint, face or screen lock before agreeing. | `stack/app/lib/link/unlock.dart` |
| image_picker 1.2.4 | https://github.com/flutter/packages | BSD-3-Clause; Apache-2.0 for parts of the Android side | Library: pick photos, take one. | `stack/app/lib/chat/attach.dart` |
| file_picker 13.6.3, android_file_picker 2.4.1 | https://github.com/miguelpruivo/flutter_file_picker | MIT | Library: pick files. | `stack/app/lib/chat/attach.dart` |
| just_audio 0.10.6, audio_session 0.2.4 | https://github.com/ryanheise/just_audio | MIT; AndroidX Media3: Apache-2.0 | Libraries: play her voice messages, stop for a call or unplugged earphones. | `stack/app/lib/chat/voice_player.dart` |
| Robolectric 4.18.1, JUnit 4.13.2 | https://github.com/robolectric/robolectric | MIT; JUnit: EPL-1.0 | Test only, not in the app. | `stack/app/android/app/src/test/` |

 No code copied; rules written in our own words.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| Graphiti (getzep) @ `25279ec4` | https://github.com/getzep/graphiti | Apache-2.0 | Approach only (`extract_edges.py`, `edges.py`): every fact points back to the message it came from; earlier messages are only for understanding what is being referred to; the code rejects what does not match. | `xl_mind._quote_check`, `xl_bond.quote` |
| mem0 (mem0ai) @ `01e71093` | https://github.com/mem0ai/mem0 | Apache-2.0 | Approach only (`configs/prompts.py`): facts come from the user's messages only; the assistant's words count only when he clearly confirms them. | `xl_sort.SYSTEM` |

 No code copied; rules written in our own words.

| Project | URL | Licence | What was used | Where |
|---|---|---|---|---|
| dsh-claude-style (`lib/host/session-rewind.js`) | installed npm package `dsh-claude-style` | MIT | Approach only: look at the work folder in `tools/pre-execute`, before a tool runs. | `stack/dsh-plugins/xl-keep-old/index.js` |
| DeepSeek Harness desktop app (repeat-tool-reminder docs) | installed app | see the app's licence | Approach only: a note to the model goes in the post-execute decision's `additionalContexts`. | `stack/dsh-plugins/xl-keep-old/index.js` |


Libraries from crates.io, unchanged, versions fixed in `Cargo.lock`. No code was copied into our files. Where a licence offers a choice we use MIT
(foldhash: Zlib; unicode-ident adds Unicode-3.0 for its tables). TLS and certificates come from Windows (SChannel), no C code is compiled.
rust-anything 6.4.1 (MIT) was only used to compare old and new; it is not part of the program.

| Package | URL | Licence | Use |
|---|---|---|---|
| aho-corasick 1.1.5 | https://github.com/BurntSushi/aho-corasick | Unlicense OR MIT | in the program |
| autocfg 1.5.2 | https://github.com/cuviper/autocfg | Apache-2.0 OR MIT | build or test only |
| base64 0.23.1 | https://github.com/marshallpierce/rust-base64 | MIT OR Apache-2.0 | in the program |
| base64ct 1.8.3 | https://github.com/RustCrypto/formats | Apache-2.0 OR MIT | in the program |
| bytes 1.12.2 | https://github.com/tokio-rs/bytes | MIT | in the program |
| cfg-if 1.0.5 | https://github.com/rust-lang/cfg-if | MIT OR Apache-2.0 | build or test only |
| chrono 0.4.46 | https://github.com/chronotope/chrono | MIT OR Apache-2.0 | in the program |
| der 0.8.3 | https://github.com/RustCrypto/formats | Apache-2.0 OR MIT | in the program |
| equivalent 1.0.3 | https://github.com/indexmap-rs/equivalent | Apache-2.0 OR MIT | in the program |
| fastrand 2.5.0 | https://github.com/smol-rs/fastrand | Apache-2.0 OR MIT | build or test only |
| foldhash 0.2.0 | https://github.com/orlp/foldhash | Zlib | in the program |
| getrandom 0.4.4 | https://github.com/rust-random/getrandom | MIT OR Apache-2.0 | build or test only |
| hashbrown 0.17.2 | https://github.com/rust-lang/hashbrown | MIT OR Apache-2.0 | in the program |
| http 1.6.0 | https://github.com/hyperium/http | MIT OR Apache-2.0 | in the program |
| httparse 1.10.1 | https://github.com/seanmonstar/httparse | MIT OR Apache-2.0 | in the program |
| indexmap 2.15.0 | https://github.com/indexmap-rs/indexmap | Apache-2.0 OR MIT | in the program |
| itoa 1.0.19 | https://github.com/dtolnay/itoa | MIT OR Apache-2.0 | in the program |
| log 0.4.35 | https://github.com/rust-lang/log | MIT OR Apache-2.0 | in the program |
| memchr 2.8.4 | https://github.com/BurntSushi/memchr | Unlicense OR MIT | in the program |
| native-tls 0.2.18 | https://github.com/rust-native-tls/rust-native-tls | MIT OR Apache-2.0 | in the program |
| num-traits 0.2.19 | https://github.com/rust-num/num-traits | MIT OR Apache-2.0 | in the program |
| once_cell 1.21.4 | https://github.com/matklad/once_cell | MIT OR Apache-2.0 | build or test only |
| pem-rfc7468 1.0.0 | https://github.com/RustCrypto/formats | Apache-2.0 OR MIT | in the program |
| percent-encoding 2.3.2 | https://github.com/servo/rust-url/ | MIT OR Apache-2.0 | in the program |
| proc-macro2 1.0.113 | https://github.com/dtolnay/proc-macro2 | MIT OR Apache-2.0 | build or test only |
| quote 1.0.47 | https://github.com/dtolnay/quote | MIT OR Apache-2.0 | build or test only |
| regex 1.13.2 | https://github.com/rust-lang/regex | MIT OR Apache-2.0 | in the program |
| regex-automata 0.4.19 | https://github.com/rust-lang/regex | MIT OR Apache-2.0 | in the program |
| regex-syntax 0.8.12 | https://github.com/rust-lang/regex | MIT OR Apache-2.0 | in the program |
| rustls-pki-types 1.16.0 | https://github.com/rustls/pki-types | MIT OR Apache-2.0 | in the program |
| schannel 0.1.31 | https://github.com/steffengy/schannel-rs | MIT | in the program |
| serde 1.0.230 | https://github.com/serde-rs/serde | MIT OR Apache-2.0 | in the program |
| serde_core 1.0.230 | https://github.com/serde-rs/serde | MIT OR Apache-2.0 | in the program |
| serde_derive 1.0.230 | https://github.com/serde-rs/serde | MIT OR Apache-2.0 | build or test only |
| serde_json 1.0.157 | https://github.com/serde-rs/json | MIT OR Apache-2.0 | in the program |
| syn 3.0.12 | https://github.com/dtolnay/syn | MIT OR Apache-2.0 | build or test only |
| tempfile 3.27.0 | https://github.com/Stebalien/tempfile | MIT OR Apache-2.0 | build or test only |
| unicode-ident 1.0.27 | https://github.com/dtolnay/unicode-ident | (MIT OR Apache-2.0) AND Unicode-3.0 | build or test only |
| ureq 3.6.1 | https://github.com/algesten/ureq | MIT OR Apache-2.0 | in the program |
| ureq-proto 0.7.3 | https://github.com/algesten/ureq-proto | MIT OR Apache-2.0 | in the program |
| utf8-zero 0.8.1 | https://github.com/algesten/utf8-zero | MIT OR Apache-2.0 | in the program |
| wait-timeout 0.2.1 | https://github.com/alexcrichton/wait-timeout | MIT/Apache-2.0 | in the program |
| windows-link 0.2.1 | https://github.com/microsoft/windows-rs | MIT OR Apache-2.0 | in the program |
| windows-sys 0.61.2 | https://github.com/microsoft/windows-rs | MIT OR Apache-2.0 | build or test only |
| zeroize 1.9.2 | https://github.com/RustCrypto/utils | Apache-2.0 OR MIT | in the program |
| zmij 1.0.23 | https://github.com/dtolnay/zmij | MIT | in the program |

Named in `Cargo.lock` but only for other systems, never compiled here (45): android_system_properties 0.1.7 (MIT OR Apache-2.0); bitflags 2.13.2 (MIT OR Apache-2.0); bumpalo 3.20.4 (MIT OR Apache-2.0); cc 1.16.0 (MIT OR Apache-2.0); core-foundation 0.10.1 (MIT OR Apache-2.0); core-foundation-sys 0.8.7 (MIT OR Apache-2.0); errno 0.3.15 (MIT OR Apache-2.0); find-msvc-tools 0.1.18 (MIT OR Apache-2.0); foreign-types 0.3.2 (MIT/Apache-2.0); foreign-types-shared 0.1.1 (MIT/Apache-2.0); futures-core 0.3.34 (MIT OR Apache-2.0); futures-task 0.3.34 (MIT OR Apache-2.0); futures-util 0.3.34 (MIT OR Apache-2.0); iana-time-zone 0.1.65 (MIT OR Apache-2.0); iana-time-zone-haiku 0.1.2 (MIT OR Apache-2.0); js-sys 0.3.108 (MIT OR Apache-2.0); libc 0.2.192 (MIT OR Apache-2.0); linux-raw-sys 0.12.1 (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT); openssl 0.10.83 (Apache-2.0); openssl-macros 0.1.2 (MIT OR Apache-2.0); openssl-probe 0.2.2 (MIT OR Apache-2.0); openssl-sys 0.9.119 (MIT); pin-project-lite 0.2.19 (Apache-2.0 OR MIT); pkg-config 0.3.34 (MIT OR Apache-2.0); r-efi 7.2.0 (MIT OR Apache-2.0 OR LGPL-2.1-or-later); rustix 1.1.7 (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT); rustversion 1.0.23 (MIT OR Apache-2.0); security-framework 3.7.0 (MIT OR Apache-2.0); security-framework-sys 2.17.0 (MIT OR Apache-2.0); shlex 2.0.1 (MIT OR Apache-2.0); slab 0.4.12 (MIT); syn 2.0.119 (MIT OR Apache-2.0); tokio 1.55.1 (MIT); vcpkg 0.2.15 (MIT/Apache-2.0); wasm-bindgen 0.2.131 (MIT OR Apache-2.0); wasm-bindgen-macro 0.2.131 (MIT OR Apache-2.0); wasm-bindgen-macro-support 0.2.131 (MIT OR Apache-2.0); wasm-bindgen-shared 0.2.131 (MIT OR Apache-2.0); windows-core 0.62.2 (MIT OR Apache-2.0); windows-implement 0.60.2 (MIT OR Apache-2.0); windows-interface 0.59.3 (MIT OR Apache-2.0); windows-link 0.101.0 (MIT OR Apache-2.0); windows-result 0.4.1 (MIT OR Apache-2.0); windows-strings 0.5.1 (MIT OR Apache-2.0); windows-sys 0.101.0 (MIT OR Apache-2.0).
