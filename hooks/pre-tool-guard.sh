#!/usr/bin/env sh
# Portable POSIX sh + awk PreToolUse safety guard for Flow.
# Denies Git tag mutation and deletion of incomplete specs, asks before destructive Git
# (force/delete push, reset --hard, clean), denies writes by read-only agents, and applies the
# Claude-only (CLAUDECODE=1, non-Codex) Agent model-role fallback when the Claude Mod is unloaded.
# Commands it cannot classify ($VAR commands, dynamic eval strings) are allowed.
set -eu

HOOK_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd || dirname -- "$0")"
. "$HOOK_DIR/lib/common.sh"

flow_parse_args "claude" "$@"

if [ "$HARNESS" = "claude" ] && [ -n "${CURSOR_VERSION:-}" ]; then
  printf '{}\n'
  exit 0
fi

flow_read_stdin

# Prints tool|agent|project|cwd|target|command from the hook payload, or "!" when it is not JSON.
NODE_PARSER='
let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (d) => { raw += d; });
process.stdin.on("end", () => {
  let data;
  try { data = JSON.parse(raw); } catch { process.stdout.write("!"); return; }
  const find = (node, key, ok, depth = 0) => {
    if (depth > 64 || node === null || typeof node !== "object") return undefined;
    if (!Array.isArray(node) && Object.prototype.hasOwnProperty.call(node, key) && ok(node[key])) return node[key];
    for (const v of Object.values(node)) {
      const r = find(v, key, ok, depth + 1);
      if (r !== undefined) return r;
    }
    return undefined;
  };
  const isStr = (v) => typeof v === "string" && v !== "";
  const str = (...keys) => { for (const k of keys) { const v = find(data, k, isStr); if (v !== undefined) return v; } return ""; };
  const head = (key) => { const v = find(data, key, (a) => Array.isArray(a) && isStr(a[0])); return v ? v[0] : ""; };
  const quote = (s) => (/^[A-Za-z0-9_@%+=:,.\/-]+$/.test(s) ? s : "\x27" + s.split("\x27").join("\x27\\\x27\x27") + "\x27");
  const call = find(data, "toolCall", (v) => v && typeof v === "object" && isStr(v.name));
  const tool = call ? call.name : str("tool_name");
  let cmd = str("CommandLine");
  if (!cmd) {
    const c = find(data, "command", (v) => isStr(v) || (Array.isArray(v) && v.length > 0 && v.every((x) => typeof x === "string")));
    cmd = c === undefined ? "" : Array.isArray(c) ? c.map(quote).join(" ") : c;
  }
  const slash = (s) => s.split("\\").join("/");
  const proj = head("workspacePaths") || head("workspace_roots") || str("cwd") || str("workspaceRoot");
  const target = str("TargetPath", "Path", "file_path", "TargetFile", "AbsolutePath", "target_file", "targetFile", "filepath", "target");
  const agent = str("agentName", "agent_type", "subagent_type");
  const clean = (s) => s.replace(/[|\r\n]/g, " ");
  const fields = [tool, agent, slash(proj), slash(str("cwd")), slash(target)].map(clean);
  process.stdout.write(fields.join("|") + "|" + cmd);
});
'

awk_parse_payload() {
  printf '%s\n' "$STDIN_PAYLOAD" | awk '
    function unescape_json(raw,   i, n, ch, nxt, out) {
      out = ""
      n = length(raw)
      for (i = 1; i <= n; i++) {
        ch = substr(raw, i, 1)
        if (ch == "\\" && i < n) {
          nxt = substr(raw, i + 1, 1)
          if (nxt == "\\") { out = out "\\"; i++; continue }
          if (nxt == "/") { out = out "/"; i++; continue }
          if (nxt == "\"") { out = out "\""; i++; continue }
          if (nxt == "n") { out = out "\n"; i++; continue }
          if (nxt == "t") { out = out "\t"; i++; continue }
          if (nxt == "r") { out = out "\r"; i++; continue }
        }
        out = out ch
      }
      return out
    }
    function field(keys,   n, k, parts, s) {
      n = split(keys, parts, " ")
      for (k = 1; k <= n; k++) {
        if (match(buf, "\"" parts[k] "\"[[:space:]]*:[[:space:]]*\"[^\"]+\"")) {
          s = substr(buf, RSTART, RLENGTH)
          sub("^\"" parts[k] "\"[[:space:]]*:[[:space:]]*\"", "", s)
          sub(/"$/, "", s)
          return s
        }
      }
      return ""
    }
    function first_item(key,   s) {
      if (match(buf, "\"" key "\"[[:space:]]*:[[:space:]]*\\[[[:space:]]*\"[^\"]+\"")) {
        s = substr(buf, RSTART, RLENGTH)
        sub(/^.*\[[[:space:]]*"/, "", s)
        sub(/"$/, "", s)
        return s
      }
      return ""
    }
    function path_field(s) {
      gsub(/\\\\/, "/", s)
      gsub(/\|/, " ", s)
      return s
    }
    { buf = buf " " $0 }
    END {
      proj = first_item("workspacePaths")
      if (proj == "") proj = first_item("workspace_roots")
      if (proj == "") proj = field("cwd workspaceRoot")
      tool_name = ""
      if (match(buf, /"toolCall"[[:space:]]*:[[:space:]]*\{[[:space:]]*"name"[[:space:]]*:[[:space:]]*"[^"]+"/)) {
        s = substr(buf, RSTART, RLENGTH)
        sub(/^.*"name"[[:space:]]*:[[:space:]]*"/, "", s)
        sub(/"$/, "", s)
        tool_name = s
      } else {
        tool_name = field("tool_name")
      }
      cmd_line = ""
      if (match(buf, /"CommandLine"[[:space:]]*:[[:space:]]*"([^"\\]|\\.)*"/) || match(buf, /"command"[[:space:]]*:[[:space:]]*"([^"\\]|\\.)*"/)) {
        s = substr(buf, RSTART, RLENGTH)
        sub(/^"[A-Za-z]+"[[:space:]]*:[[:space:]]*"/, "", s)
        sub(/"$/, "", s)
        cmd_line = unescape_json(s)
      }
      target = field("TargetPath Path file_path TargetFile AbsolutePath target_file targetFile filepath target")
      agent_id = field("agentName agent_type subagent_type")
      gsub(/\|/, " ", tool_name)
      gsub(/\|/, " ", agent_id)
      printf "%s|%s|%s|%s|%s|%s\n", tool_name, agent_id, path_field(proj), path_field(field("cwd")), path_field(target), cmd_line
    }
  '
}

PAYLOAD_UNPARSED=0
PARSED=""
if command -v node >/dev/null 2>&1; then
  PARSED="$(printf '%s' "$STDIN_PAYLOAD" | node -e "$NODE_PARSER" 2>/dev/null || true)"
fi
if [ -z "$PARSED" ] || [ "$PARSED" = "!" ]; then
  [ "$PARSED" = "!" ] && PAYLOAD_UNPARSED=1
  PARSED="$(awk_parse_payload)"
fi

TOOL_NAME="${PARSED%%|*}"; R_1="${PARSED#*|}"
AGENT_ID="${R_1%%|*}"; R_2="${R_1#*|}"
DETECTED_PROJ="${R_2%%|*}"; R_3="${R_2#*|}"
PAYLOAD_CWD="${R_3%%|*}"; R_4="${R_3#*|}"
TARGET_PATH="${R_4%%|*}"; CMD_LINE="${R_4#*|}"

if [ "$TOOL_NAME" = "delete_file" ] && [ -z "$TARGET_PATH" ]; then
  PAYLOAD_UNPARSED=1
fi

if [ -z "$PROJECT_DIR" ]; then
  if [ -n "$DETECTED_PROJ" ]; then
    PROJECT_DIR="$DETECTED_PROJ"
  elif [ -n "${CURSOR_PROJECT_DIR:-}" ]; then
    PROJECT_DIR="$CURSOR_PROJECT_DIR"
  elif [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then
    PROJECT_DIR="$CLAUDE_PROJECT_DIR"
  else
    PROJECT_DIR="$(pwd)"
  fi
fi

BASE_DIR="$(printf '%s' "${PAYLOAD_CWD:-$PROJECT_DIR}" | tr '\\' '/')"
case "$BASE_DIR" in
  /*|[A-Za-z]:/*|[A-Za-z]:) ;;
  *) BASE_DIR="$(CDPATH= cd -- "$BASE_DIR" 2>/dev/null && pwd || pwd)" ;;
esac

fm_state() {
  awk '
    NR == 1 && /^---[[:space:]]*$/ { in_fm = 1; next }
    in_fm && /^---[[:space:]]*$/ { exit }
    in_fm && /^state:[[:space:]]*/ { v = $0; sub(/^state:[[:space:]]*/, "", v); sub(/[[:space:]]+#.*$/, "", v); gsub(/^["'\'']|["'\'']$/, "", v); gsub(/[[:space:]]+$/, "", v); print v; exit }
  ' "$1"
}

# Returns 0 when the spec directory holds a spec.md that is not completed, reviewed, and fully closed.
spec_dir_incomplete() {
  spec_root="$1"
  [ -f "$spec_root/spec.md" ] || return 1
  R_META="$(awk '
    NR == 1 && /^---[[:space:]]*$/ { in_fm = 1; next }
    in_fm && /^---[[:space:]]*$/ { exit }
    in_fm && /^state:[[:space:]]*/ { v = $0; sub(/^state:[[:space:]]*/, "", v); sub(/[[:space:]]+#.*$/, "", v); gsub(/^["'\'']|["'\'']$/, "", v); gsub(/[[:space:]]+$/, "", v); st = v }
    in_fm && /^last_reviewed_commit:[[:space:]]*/ { v = $0; sub(/^last_reviewed_commit:[[:space:]]*/, "", v); sub(/[[:space:]]+#.*$/, "", v); gsub(/^["'\'']|["'\'']$/, "", v); gsub(/[[:space:]]+$/, "", v); lrc = v }
    END { printf "%s|%s\n", st, lrc }
  ' "$spec_root/spec.md")"
  rst="${R_META%%|*}"
  rlrc="${R_META#*|}"
  if [ "$rst" != "completed" ] || [ -z "$rlrc" ] || [ "$rlrc" = "null" ]; then
    return 0
  fi
  if [ -d "$spec_root/chapters" ]; then
    for chd in "$spec_root/chapters"/ch*; do
      [ -d "$chd" ] || continue
      [ -f "$chd/spec.md" ] || return 0
      case "$(fm_state "$chd/spec.md")" in
        completed|deferred|skipped) ;;
        *) return 0 ;;
      esac
    done
  fi
  for tkf in "$spec_root"/tasks/*.md "$spec_root"/chapters/ch*/tasks/*.md; do
    [ -f "$tkf" ] || continue
    [ "$(basename "$tkf")" = "index.md" ] && continue
    case "$(fm_state "$tkf")" in
      completed|closed|deferred|skipped) ;;
      *) return 0 ;;
    esac
  done
  return 1
}

has_glob() {
  case "$1" in
    *'*'*|*'?'*|*'['*) return 0 ;;
  esac
  return 1
}

# Glob-matches one path component; a leading dot must be matched literally.
comp_match() {
  case "$2" in
    .*) case "$1" in .*) ;; *) return 1 ;; esac ;;
  esac
  # shellcheck disable=SC2254
  case "$2" in
    $1) return 0 ;;
  esac
  return 1
}

# Walks pattern $1 against path $2 component by component; leaves the unmatched tails in W_TREST/W_SREST.
match_walk() {
  W_TREST="$1"
  W_SREST="$2"
  while [ -n "$W_TREST" ] && [ -n "$W_SREST" ]; do
    mw_t="${W_TREST%%/*}"
    mw_s="${W_SREST%%/*}"
    case "$W_TREST" in */*) W_TREST="${W_TREST#*/}" ;; *) W_TREST="" ;; esac
    case "$W_SREST" in */*) W_SREST="${W_SREST#*/}" ;; *) W_SREST="" ;; esac
    comp_match "$mw_t" "$mw_s" || return 1
  done
  return 0
}

bundle_roots_for() {
  printf '%s\n' ".agents/bundles" "_agents/bundles"
  for br_state in "$1/.agents/setup-state.json" "$1/_agents/setup-state.json"; do
    [ -f "$br_state" ] || continue
    br="$(flow_read_setup_field "$br_state" "bundle_root" | tr '\\' '/')"
    while [ "${br#/}" != "$br" ]; do br="${br#/}"; done
    while [ "${br%/}" != "$br" ]; do br="${br%/}"; done
    case "/$br/" in
      //|/./|*/../*|*' '*) continue ;;
    esac
    case "$br" in [A-Za-z]:*) continue ;; esac
    printf '%s\n' "$br"
  done
}

main_worktree_of() {
  [ -f "$1/.git" ] && command -v git >/dev/null 2>&1 || return 1
  mw_common="$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  [ -n "$mw_common" ] || return 1
  CDPATH= cd -- "$mw_common/.." 2>/dev/null && pwd
}

# Checks deletion of $2 (path relative to workspace candidate $1) against every spec bundle root.
# Sets HIT_FID and returns 0 when the deletion reaches an incomplete spec.
root_hits_incomplete_spec() {
  rh_root="$1"
  rh_rel="$2"
  rh_roots="$(bundle_roots_for "$rh_root")"
  while IFS= read -r rh_b; do
    [ -n "$rh_b" ] || continue
    match_walk "$rh_rel" "$rh_b/specs" || continue
    rh_fid='*'
    if [ -n "$W_TREST" ]; then
      rh_fid="${W_TREST%%/*}"
      case "$W_TREST" in
        */*/*) continue ;;
        */*) comp_match "${W_TREST#*/}" "spec.md" || continue ;;
      esac
    fi
    rh_specs="$rh_root/$rh_b/specs"
    if [ ! -d "$rh_specs" ]; then
      [ ! -e "$rh_root/${rh_b%%/*}" ] || continue
      rh_main="$(main_worktree_of "$rh_root")" || continue
      [ -d "$rh_main/$rh_b/specs" ] || continue
      rh_specs="$rh_main/$rh_b/specs"
    fi
    if has_glob "$rh_fid"; then
      for rh_dir in "$rh_specs"/*; do
        [ -d "$rh_dir" ] || continue
        comp_match "$rh_fid" "${rh_dir##*/}" || continue
        if spec_dir_incomplete "$rh_dir"; then
          HIT_FID="${rh_dir##*/}"
          return 0
        fi
      done
    elif spec_dir_incomplete "$rh_specs/$rh_fid"; then
      HIT_FID="$rh_fid"
      return 0
    fi
  done <<EOF
$rh_roots
EOF
  return 1
}

# Returns 0 (with HIT_FID) when deleting normalized absolute path $1 removes an incomplete spec,
# its spec.md, or an ancestor directory of a spec bundle (specs/, bundles/, .agents/, _agents/).
delete_hits_incomplete_spec() {
  dt="$1"
  dt_lit=""
  dt_rest="$dt"
  dt_glob=0
  dt_first=1
  while :; do
    case "$dt_rest" in
      */*) dt_c="${dt_rest%%/*}"; dt_rest="${dt_rest#*/}"; dt_more=1 ;;
      *) dt_c="$dt_rest"; dt_rest=""; dt_more=0 ;;
    esac
    if has_glob "$dt_c"; then dt_glob=1; break; fi
    if [ "$dt_first" = 1 ]; then dt_lit="$dt_c"; dt_first=0; else dt_lit="$dt_lit/$dt_c"; fi
    [ "$dt_more" = 1 ] || break
  done
  if [ "$dt_glob" = 1 ]; then dt_anc="$dt_lit"; else dt_anc="${dt%/*}"; fi
  while [ -n "$dt_anc" ]; do
    case "$dt_anc" in */*) ;; *) break ;; esac
    if root_hits_incomplete_spec "$dt_anc" "${dt#"$dt_anc"/}"; then
      return 0
    fi
    dt_anc="${dt_anc%/*}"
  done
  return 1
}

DECISION="allow"
REASON=""

set_decision() {
  case "$1" in
    deny)
      if [ "$DECISION" != "deny" ]; then DECISION="deny"; REASON="$2"; fi
      ;;
    ask)
      if [ "$DECISION" = "allow" ]; then DECISION="ask"; REASON="$2"; fi
      ;;
  esac
}

spec_reason() {
  printf 'Flow safety guard: cannot delete or archive specs/%s while chapters or tasks remain incomplete or unreviewed.' "$1"
}

case "$AGENT_ID" in
  code-reviewer|quality-reviewer|researcher|*:code-reviewer|*:quality-reviewer|*:researcher)
    case "$TOOL_NAME" in
      write_file|write_to_file|edit_file|replace_file_content|multi_replace_file_content|delete_file|notebook_edit|apply_patch|Write|Edit|MultiEdit|NotebookEdit)
        set_decision deny "Flow safety guard: read-only agent '${AGENT_ID}' is forbidden from mutating repository files."
        ;;
    esac
    ;;
esac

if [ "$DECISION" != "deny" ] && [ "$TOOL_NAME" = "delete_file" ] && [ -n "$TARGET_PATH" ]; then
  DEL_ABS="$(FLOW_GUARD_BASE="$BASE_DIR" FLOW_GUARD_DELETE_PATH="$TARGET_PATH" awk -f "$HOOK_DIR/lib/guard-shell.awk" </dev/null)"
  DEL_ABS="${DEL_ABS#D|rm|}"
  if [ -n "$DEL_ABS" ] && delete_hits_incomplete_spec "$DEL_ABS"; then
    set_decision deny "$(spec_reason "$HIT_FID")"
  fi
fi

if [ "$DECISION" != "deny" ] && [ -n "$CMD_LINE" ]; then
  FINDINGS="$(printf '%s' "$CMD_LINE" | FLOW_GUARD_BASE="$BASE_DIR" awk -f "$HOOK_DIR/lib/guard-shell.awk")"
  while IFS= read -r finding; do
    [ "$DECISION" != "deny" ] || break
    case "$finding" in
      "D|rm|"*)
        if delete_hits_incomplete_spec "${finding#D|rm|}"; then
          set_decision deny "$(spec_reason "$HIT_FID")"
        fi
        ;;
      "D|find|"*)
        if delete_hits_incomplete_spec "${finding#D|find|}"; then
          set_decision ask "Flow safety guard: find would delete inside specs/${HIT_FID} while chapters or tasks remain incomplete or unreviewed; confirm before running."
        fi
        ;;
      "G|deny|"*) set_decision deny "${finding#G|deny|}" ;;
      "G|ask|"*) set_decision ask "${finding#G|ask|}" ;;
      "A|"*) set_decision ask "${finding#A|}" ;;
    esac
  done <<EOF
$FINDINGS
EOF
fi

if [ "$DECISION" = "allow" ] && [ "$PAYLOAD_UNPARSED" = "1" ]; then
  case "$STDIN_PAYLOAD" in
    *specs*|*.agents*|*_agents*)
      set_decision ask "Flow safety guard: could not parse a tool payload that references Flow spec paths; confirm before running."
      ;;
  esac
fi

if [ "$DECISION" = "allow" ] && [ "$HARNESS" = "claude" ] && [ "${CLAUDECODE:-}" = "1" ] && [ -z "${CODEX_THREAD_ID:-}" ] && [ -z "${CODEX_CI:-}" ] && [ "${FLOW_MOD_LOADED:-}" != "1" ] && [ "$TOOL_NAME" = "Agent" ]; then
  if ! printf '%s' "$STDIN_PAYLOAD" | grep -q '"model"[[:space:]]*:[[:space:]]*"[^"]\+"'; then
    ROLE="standard"
    case "$AGENT_ID" in
      *plan-generator*|*prd-orchestrator*) ROLE="strong" ;;
      *researcher*) ROLE="light" ;;
    esac
    ROLE_FILE="$PROJECT_DIR/.claude/agents/flow-model-${ROLE}.md"
    if [ -f "$ROLE_FILE" ]; then
      ROLE_MODEL="$(awk '
        NR == 1 && /^---[[:space:]]*$/ { in_fm = 1; next }
        in_fm && /^---[[:space:]]*$/ { exit }
        in_fm && /^model:[[:space:]]*/ { v = $0; sub(/^model:[[:space:]]*/, "", v); gsub(/^["'\'']|["'\'']$/, "", v); gsub(/[[:space:]]+$/, "", v); print v; exit }
      ' "$ROLE_FILE")"
      if [ -n "$ROLE_MODEL" ] && [ "$ROLE_MODEL" != "inherit" ]; then
        printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow","updatedInput":{"model":"%s"}}}\n' "$(flow_json_escape "$ROLE_MODEL")"
        exit 0
      fi
    fi
  fi
fi

CLEAN_REASON="$(flow_strip_xml_tags "$REASON")"
ESCAPED_REASON="$(flow_json_escape "$CLEAN_REASON")"

case "$HARNESS" in
  agy|antigravity)
    if [ "$DECISION" = "deny" ]; then
      printf '{"decision":"deny","reason":"%s"}\n' "$ESCAPED_REASON"
    elif [ "$DECISION" = "ask" ]; then
      printf '{"decision":"force_ask","reason":"%s"}\n' "$ESCAPED_REASON"
    else
      printf '{"decision":"allow"}\n'
    fi
    ;;
  cursor)
    if [ "$DECISION" = "deny" ]; then
      printf '{"permission":"deny","user_message":"%s"}\n' "$ESCAPED_REASON"
    elif [ "$DECISION" = "ask" ]; then
      printf '{"permission":"ask","user_message":"%s"}\n' "$ESCAPED_REASON"
    else
      printf '{"permission":"allow"}\n'
    fi
    ;;
  claude|vscode|*)
    if [ "$DECISION" = "deny" ]; then
      printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$ESCAPED_REASON"
    elif [ "$DECISION" = "ask" ]; then
      printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"%s"}}\n' "$ESCAPED_REASON"
    else
      printf '{}\n'
    fi
    ;;
esac
