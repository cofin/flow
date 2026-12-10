# Shell command analyzer for hooks/pre-tool-guard.sh (POSIX awk: mawk, gawk, BSD, busybox).
# Reads one command line on stdin and prints one finding per line:
#   D|rm|<path>            path removed by rm, rmdir, unlink, Remove-Item, or git rm
#   D|find|<path>          start path of find -delete or find -exec rm
#   G|deny|<reason>        Git tag mutation or tag push
#   G|ask|<reason>         destructive Git (force/delete push, reset --hard, clean)
#   A|<reason>             input the analyzer cannot model; the hook asks for confirmation
# Environment: FLOW_GUARD_BASE (starting directory), FLOW_GUARD_DELETE_PATH (analyze one path, no command).
# Unrecognizable forms ($VAR commands, globs, pipes into unknown tools) produce no finding.

BEGIN {
  base = ENVIRON["FLOW_GUARD_BASE"]
  home = ENVIRON["HOME"]
  delete_path = ENVIRON["FLOW_GUARD_DELETE_PATH"]
  OPEN = "\001("
  CLOSE = "\001)"
  MAXQ = 16
  MAXDEPTH = 8
  MAXPAREN = 32
  MAXBRACE = 64
  MSG_TAG = "Flow safety guard: creating, deleting, or pushing Git tags is forbidden by Flow discipline."
  MSG_FORCE = "Flow safety guard: destructive Git force-push requires explicit user confirmation."
  MSG_PUSH_DEL = "Flow safety guard: destructive Git push (delete, mirror, or prune) requires explicit user confirmation."
  MSG_RESET = "Flow safety guard: destructive git reset --hard requires explicit user confirmation."
  MSG_CLEAN = "Flow safety guard: destructive git clean requires explicit user confirmation (use -n to preview)."
  MSG_NEST = "Flow safety guard: command nesting exceeds what the guard can inspect; confirm before running."
  MSG_CTRL = "Flow safety guard: command contains control characters the guard cannot inspect; confirm before running."
  MSG_BRACE = "Flow safety guard: brace expansion exceeds what the guard can inspect; confirm before running."

  split("! { } if then else elif do while until", kw_list, " ")
  for (k in kw_list) KEYWORD[kw_list[k]] = 1
  split("sh bash zsh dash ksh mksh ash fish", sh_list, " ")
  for (k in sh_list) SHELL[sh_list[k]] = 1
  split("rm rmdir unlink", rm_list, " ")
  for (k in rm_list) RMCMD[rm_list[k]] = 1
  split("remove-item ri del rd erase", ps_list, " ")
  for (k in ps_list) PSDEL[ps_list[k]] = 1

  WSHORT["env"] = "uCS"; WLONG["env"] = "|--unset|--chdir|--split-string|"
  WSHORT["nice"] = "n"; WLONG["nice"] = "|--adjustment|"
  WSHORT["time"] = "of"; WLONG["time"] = "|--output|--format|"
  WSHORT["timeout"] = "sk"; WLONG["timeout"] = "|--signal|--kill-after|"; WPOS["timeout"] = 1
  WSHORT["sudo"] = "ughpCDrtUTR"
  WLONG["sudo"] = "|--user|--group|--host|--prompt|--close-from|--chdir|--role|--type|--other-user|--command-timeout|--chroot|"
  WSHORT["doas"] = "uC"; WLONG["doas"] = ""
  WSHORT["stdbuf"] = "ioe"; WLONG["stdbuf"] = "|--input|--output|--error|"
  WSHORT["xargs"] = "InLPsdEa"; WLONG["xargs"] = "|--arg-file|--delimiter|--max-args|--max-procs|--max-chars|--process-slot-var|"
  WSHORT["exec"] = "a"; WLONG["exec"] = ""
  WSHORT["command"] = ""; WLONG["command"] = ""
  WSHORT["builtin"] = ""; WLONG["builtin"] = ""
  WSHORT["nohup"] = ""; WLONG["nohup"] = ""

  if (delete_path != "") {
    print "D|rm|" combine(base, delete_path)
    skip_input = 1
    exit
  }
}

function trim(s) {
  sub(/^[ \t\n]+/, "", s)
  sub(/[ \t\n]+$/, "", s)
  return s
}

function fail_ask(msg) {
  if (!asked) {
    asked = 1
    ask_msg = msg
  }
}

function git_verdict(level, msg) {
  if (level > git_level) {
    git_level = level
    git_msg = msg
  }
}

function cmd_name(t,   b) {
  b = t
  gsub(/\\/, "/", b)
  sub(/^.*\//, "", b)
  b = tolower(b)
  sub(/\.exe$/, "", b)
  return b
}

function is_abs(p) {
  return substr(p, 1, 1) == "/" || p ~ /^[A-Za-z]:(\/|$)/
}

function norm_path(p,   parts, st, n, i, k, c, lead, absp, res) {
  gsub(/\\/, "/", p)
  gsub(/\n/, " ", p)
  lead = ""
  if (p ~ /^[A-Za-z]:/) {
    lead = toupper(substr(p, 1, 1)) ":"
    p = substr(p, 3)
  }
  absp = (substr(p, 1, 1) == "/")
  n = split(p, parts, "/")
  k = 0
  for (i = 1; i <= n; i++) {
    c = parts[i]
    if (c == "" || c == ".") continue
    if (c == "..") {
      if (k > 0 && st[k] != "..") { k--; continue }
      if (absp || lead != "") continue
    }
    st[++k] = c
  }
  res = ""
  for (i = 1; i <= k; i++) res = (i == 1) ? st[i] : res "/" st[i]
  if (lead != "") return lead "/" res
  if (absp) return "/" res
  return (res == "") ? "." : res
}

function combine(dir, p) {
  gsub(/\\/, "/", p)
  if (p == "~") p = home
  else if (substr(p, 1, 2) == "~/") p = home substr(p, 2)
  if (is_abs(p) || dir == "") return norm_path(p)
  if (p == "" || p == ".") return norm_path(dir)
  return norm_path(dir "/" p)
}

function matching_close(s, i, open_ch, close_ch,   n, depth, ch, q) {
  n = length(s)
  depth = 0
  q = ""
  for (; i <= n; i++) {
    ch = substr(s, i, 1)
    if (q != "") {
      if (ch == "\\" && q == "\"") { i++; continue }
      if (ch == q) q = ""
      continue
    }
    if (ch == "\\") { i++; continue }
    if ((ch == "'" || ch == "\"") && open_ch != "`") { q = ch; continue }
    if (open_ch == "`" && ch == "`" && depth > 0) return i
    if (ch == open_ch) { depth++; continue }
    if (ch == close_ch) {
      depth--
      if (depth == 0) return i
    }
  }
  return n
}

function flush_seg(segs) {
  cur_s = trim(cur_s)
  if (cur_s != "") segs[++nsegs] = cur_s
  cur_s = ""
}

function split_segments(cmd, segs,   i, n, ch, nxt, in_sq, in_dq, depth, k, np, pend, pdash, dash, delim, q, j, line, eol) {
  for (k in segs) delete segs[k]
  nsegs = 0
  cur_s = ""
  in_sq = 0
  in_dq = 0
  depth = 0
  np = 0
  n = length(cmd)
  for (i = 1; i <= n; i++) {
    ch = substr(cmd, i, 1)
    if (in_sq) {
      cur_s = cur_s ch
      if (ch == "'") in_sq = 0
      continue
    }
    if (in_dq) {
      if (ch == "\\" && i < n) { cur_s = cur_s ch substr(cmd, i + 1, 1); i++; continue }
      cur_s = cur_s ch
      if (ch == "\"") in_dq = 0
      continue
    }
    if (ch == "\\" && i < n) {
      nxt = substr(cmd, i + 1, 1)
      if (nxt != "\n") cur_s = cur_s ch nxt
      i++
      continue
    }
    if (ch == "'") { in_sq = 1; cur_s = cur_s ch; continue }
    if (ch == "\"") { in_dq = 1; cur_s = cur_s ch; continue }
    if (ch == "#" && (cur_s == "" || substr(cur_s, length(cur_s), 1) ~ /[ \t]/)) {
      while (i < n && substr(cmd, i + 1, 1) != "\n") i++
      continue
    }
    if (ch == "`") {
      j = matching_close(cmd, i, "`", "`")
      cur_s = cur_s substr(cmd, i, j - i + 1)
      i = j
      continue
    }
    if (ch == "(") {
      if (trim(cur_s) == "") {
        cur_s = ""
        segs[++nsegs] = OPEN
        depth++
        continue
      }
      j = matching_close(cmd, i, "(", ")")
      cur_s = cur_s substr(cmd, i, j - i + 1)
      i = j
      continue
    }
    if (ch == ")") {
      if (depth > 0) {
        flush_seg(segs)
        segs[++nsegs] = CLOSE
        depth--
        continue
      }
      cur_s = cur_s ch
      continue
    }
    if (ch == "<" && substr(cmd, i + 1, 1) == "<") {
      if (substr(cmd, i + 2, 1) == "<") {
        cur_s = cur_s "<<<"
        i += 2
        continue
      }
      i += 2
      dash = 0
      if (substr(cmd, i, 1) == "-") { dash = 1; i++ }
      while (i <= n && substr(cmd, i, 1) ~ /[ \t]/) i++
      delim = ""
      while (i <= n) {
        ch = substr(cmd, i, 1)
        if (ch ~ /[ \t\n;&|<>()]/) break
        if (ch == "'" || ch == "\"") {
          q = ch
          i++
          while (i <= n && substr(cmd, i, 1) != q) { delim = delim substr(cmd, i, 1); i++ }
          i++
          continue
        }
        if (ch == "\\") { i++; delim = delim substr(cmd, i, 1); i++; continue }
        delim = delim ch
        i++
      }
      i--
      if (delim != "") { np++; pend[np] = delim; pdash[np] = dash }
      cur_s = cur_s " "
      continue
    }
    if (ch == "\n") {
      flush_seg(segs)
      for (k = 1; k <= np; k++) {
        while (i < n) {
          eol = index(substr(cmd, i + 1), "\n")
          line = (eol > 0) ? substr(cmd, i + 1, eol - 1) : substr(cmd, i + 1)
          i = (eol > 0) ? i + eol : n
          if (pdash[k]) sub(/^\t+/, "", line)
          if (line == pend[k]) break
        }
      }
      np = 0
      continue
    }
    if (ch == "&" && (substr(cur_s, length(cur_s), 1) ~ /[<>]/ || substr(cmd, i + 1, 1) == ">")) { cur_s = cur_s ch; continue }
    if (ch == "|" && substr(cur_s, length(cur_s), 1) == ">") { cur_s = cur_s ch; continue }
    if (ch == ";" || ch == "|" || ch == "&") { flush_seg(segs); continue }
    cur_s = cur_s ch
  }
  flush_seg(segs)
  while (depth > 0) { segs[++nsegs] = CLOSE; depth-- }
  return nsegs
}

function end_tok(toks) {
  if (has_tok) {
    if (redir_skip) redir_skip = 0
    else toks[++ntok] = tok_s
  }
  tok_s = ""
  has_tok = 0
  tok_quoted = 0
}

function tokenize(seg, toks,   i, n, ch, nxt, in_sq, in_dq, k, j, op) {
  for (k in toks) delete toks[k]
  ntok = 0
  tok_s = ""
  has_tok = 0
  tok_quoted = 0
  redir_skip = 0
  in_sq = 0
  in_dq = 0
  n = length(seg)
  for (i = 1; i <= n; i++) {
    ch = substr(seg, i, 1)
    if (in_sq) {
      if (ch == "'") in_sq = 0
      else tok_s = tok_s ch
      continue
    }
    if (in_dq) {
      if (ch == "\"") in_dq = 0
      else if (ch == "\\" && i < n && index("\"\\$`", substr(seg, i + 1, 1))) { tok_s = tok_s substr(seg, i + 1, 1); i++ }
      else tok_s = tok_s ch
      continue
    }
    if (ch == " " || ch == "\t" || ch == "\n") { end_tok(toks); continue }
    if (ch == "'") { in_sq = 1; has_tok = 1; tok_quoted = 1; continue }
    if (ch == "\"") { in_dq = 1; has_tok = 1; tok_quoted = 1; continue }
    if (ch == "\\" && i < n) {
      nxt = substr(seg, i + 1, 1)
      if (index(" \t\"'\\;&|<>()`$", nxt)) {
        tok_s = tok_s nxt
        has_tok = 1
        tok_quoted = 1
        i++
        continue
      }
    }
    if (ch == "(" || ch == "`") {
      j = matching_close(seg, i, ch, (ch == "(") ? ")" : "`")
      tok_s = tok_s substr(seg, i, j - i + 1)
      has_tok = 1
      i = j
      continue
    }
    if (ch == "<" || ch == ">" || (ch == "&" && substr(seg, i + 1, 1) == ">")) {
      if (has_tok && !tok_quoted && tok_s ~ /^[0-9]+$/) {
        tok_s = ""
        has_tok = 0
      } else {
        end_tok(toks)
      }
      if ((ch == "<" || ch == ">") && substr(seg, i + 1, 1) == "(") {
        i = matching_close(seg, i + 1, "(", ")")
        continue
      }
      op = ch
      while (i < n && index("<>&|", substr(seg, i + 1, 1))) { i++; op = op substr(seg, i, 1) }
      if (substr(op, length(op), 1) == "&" && i < n && substr(seg, i + 1, 1) ~ /[0-9-]/) {
        while (i < n && substr(seg, i + 1, 1) ~ /[0-9-]/) i++
        continue
      }
      redir_skip = 1
      continue
    }
    tok_s = tok_s ch
    has_tok = 1
  }
  end_tok(toks)
  return ntok
}

function expand_braces(tok, is_ps, out,   queue, qh, qt, cur, pre, inside, post, nopts, opts, o, cnt, k, nparts, parts, pi) {
  for (k in out) delete out[k]
  queue[1] = tok
  qh = 1
  qt = 1
  cnt = 0
  while (qh <= qt) {
    cur = queue[qh]
    qh++
    if (match(cur, /[{][^{}]*,[^{}]*[}]/)) {
      pre = substr(cur, 1, RSTART - 1)
      inside = substr(cur, RSTART + 1, RLENGTH - 2)
      post = substr(cur, RSTART + RLENGTH)
      nopts = split(inside, opts, ",")
      for (o = 1; o <= nopts; o++) {
        if (qt >= MAXBRACE) { fail_ask(MSG_BRACE); break }
        queue[++qt] = pre opts[o] post
      }
    } else if (is_ps && index(cur, ",") > 0) {
      nparts = split(cur, parts, ",")
      for (pi = 1; pi <= nparts; pi++) if (parts[pi] != "") out[++cnt] = parts[pi]
    } else {
      out[++cnt] = cur
    }
  }
  return cnt
}

function emit_delete(kind, raw, is_ps,   n, k, cands) {
  n = expand_braces(raw, is_ps, cands)
  for (k = 1; k <= n; k++) {
    if (cands[k] != "") print "D|" kind "|" combine(seg_dir, cands[k])
  }
}

function enqueue(cmd, dir) {
  if (qtail >= MAXQ || cur_depth + 1 > MAXDEPTH) {
    fail_ask(MSG_NEST)
    return
  }
  qtail++
  work_cmd[qtail] = cmd
  work_dir[qtail] = dir
  work_depth[qtail] = cur_depth + 1
}

function shell_quote(s,   out, i, n, ch) {
  out = "'"
  n = length(s)
  for (i = 1; i <= n; i++) {
    ch = substr(s, i, 1)
    out = out ((ch == "'") ? "'\\''" : ch)
  }
  return out "'"
}

function join_from(toks, from, nt, quoted,   out, k) {
  out = ""
  for (k = from; k <= nt; k++) out = out (k > from ? " " : "") (quoted ? shell_quote(toks[k]) : toks[k])
  return out
}

function wrapper_opt(w, name, val) {
  if ((w == "env" && (name == "-C" || name == "--chdir")) || (w == "sudo" && (name == "-D" || name == "--chdir"))) {
    seg_dir = combine(seg_dir, val)
  }
  if (w == "env" && (name == "-S" || name == "--split-string")) {
    split_set = 1
    split_str = val
  }
}

function skip_wrapper(w, toks, nt, i,   t, sa, la, pos, eq, name, val, L, k, ch) {
  sa = WSHORT[w]
  la = WLONG[w]
  pos = WPOS[w] + 0
  i++
  while (i <= nt) {
    t = toks[i]
    if (t == "--") { i++; break }
    if ((w == "env" || w == "sudo") && t ~ /^[A-Za-z_][A-Za-z0-9_]*=/) { i++; continue }
    if (w == "env" && t == "-") { i++; continue }
    if (substr(t, 1, 2) == "--" && length(t) > 2) {
      eq = index(t, "=")
      name = eq ? substr(t, 1, eq - 1) : t
      if (la != "" && index(la, "|" name "|")) {
        if (eq) val = substr(t, eq + 1)
        else { i++; val = (i <= nt) ? toks[i] : "" }
        wrapper_opt(w, name, val)
      }
      i++
      continue
    }
    if (t ~ /^-./) {
      L = length(t)
      for (k = 2; k <= L; k++) {
        ch = substr(t, k, 1)
        if (w == "command" && (ch == "v" || ch == "V")) lookup_only = 1
        if (sa != "" && index(sa, ch)) {
          val = substr(t, k + 1)
          if (val == "") { i++; val = (i <= nt) ? toks[i] : "" }
          wrapper_opt(w, "-" ch, val)
          break
        }
      }
      i++
      continue
    }
    if (pos > 0) { pos--; i++; continue }
    break
  }
  while (pos > 0 && i <= nt) { pos--; i++ }
  return i
}

function long_abbrev(a, full, min_len,   name) {
  name = a
  sub(/=.*/, "", name)
  return length(name) >= min_len && index(full, name) == 1
}

function git_tag(toks, nt, i,   a, list_mode, create) {
  list_mode = 0
  create = 0
  for (; i <= nt; i++) {
    a = toks[i]
    if (a == "-l" || a == "--list" || a == "-v" || a == "--verify" || a ~ /^--(contains|no-contains|merged|no-merged|points-at)(=|$)/) {
      list_mode = 1
    } else if (a ~ /^(-n[0-9]*|-i|--ignore-case|--no-column|--omit-empty|--sort=.*|--format=.*|--column(=.*)?|--color(=.*)?)$/) {
      continue
    } else {
      create = 1
    }
  }
  if (create && !list_mode) git_verdict(2, MSG_TAG)
}

function git_push(toks, nt, i,   a, L, k, ch, npos, pos) {
  npos = 0
  for (; i <= nt; i++) {
    a = toks[i]
    if (a ~ /^--/ && a != "--") {
      if (long_abbrev(a, "--tags", 4) || long_abbrev(a, "--follow-tags", 5)) { git_verdict(2, MSG_TAG); continue }
      if (long_abbrev(a, "--force-with-lease", 5) || long_abbrev(a, "--force-if-includes", 5)) { git_verdict(1, MSG_FORCE); continue }
      if (long_abbrev(a, "--delete", 4) || long_abbrev(a, "--mirror", 4) || long_abbrev(a, "--prune", 5)) { git_verdict(1, MSG_PUSH_DEL); continue }
      if (a ~ /^--(push-option|repo|receive-pack|exec)$/) i++
      continue
    }
    if (a ~ /^-[A-Za-z0-9]/) {
      L = length(a)
      for (k = 2; k <= L; k++) {
        ch = substr(a, k, 1)
        if (ch == "f") git_verdict(1, MSG_FORCE)
        if (ch == "d") git_verdict(1, MSG_PUSH_DEL)
        if (ch == "o") {
          if (k == L) i++
          break
        }
      }
      continue
    }
    if (a == "--") continue
    pos[++npos] = a
  }
  for (k = 1; k <= npos; k++) {
    a = pos[k]
    if (a ~ /^\+/) git_verdict(1, MSG_FORCE)
    if (a ~ /^:./) git_verdict(1, MSG_PUSH_DEL)
    if (a ~ /(^|[+:])refs\/tags\//) git_verdict(2, MSG_TAG)
    if (k > 1 && a == "tag" && k < npos) git_verdict(2, MSG_TAG)
  }
}

function git_reset(toks, nt, i,   a) {
  for (; i <= nt; i++) {
    a = toks[i]
    if (a == "--") break
    if (long_abbrev(a, "--hard", 4)) git_verdict(1, MSG_RESET)
  }
}

function git_clean(toks, nt, i,   a, dry, L, k, ch) {
  dry = 0
  for (; i <= nt; i++) {
    a = toks[i]
    if (a == "--") break
    if (a ~ /^--/) {
      if (long_abbrev(a, "--no-dry-run", 6)) dry = 0
      else if (long_abbrev(a, "--dry-run", 3)) dry = 1
      else if (long_abbrev(a, "--exclude", 3) && index(a, "=") == 0) i++
      continue
    }
    if (a ~ /^-./) {
      L = length(a)
      for (k = 2; k <= L; k++) {
        ch = substr(a, k, 1)
        if (ch == "n") dry = 1
        if (ch == "e") {
          if (k == L) i++
          break
        }
      }
    }
  }
  if (!dry) git_verdict(1, MSG_CLEAN)
}

function git_rm(toks, nt, i,   a, endopts, k, skip) {
  skip = 0
  for (k = i; k <= nt; k++) {
    if (toks[k] == "--") break
    if (toks[k] == "--cached" || toks[k] == "-n" || toks[k] == "--dry-run") skip = 1
  }
  if (skip) return
  endopts = 0
  for (; i <= nt; i++) {
    a = toks[i]
    if (!endopts && a == "--") { endopts = 1; continue }
    if (!endopts && a ~ /^-/) continue
    emit_delete("rm", a, 0)
  }
}

function git_analyze(toks, nt, i,   t, sub_cmd) {
  i++
  while (i <= nt) {
    t = toks[i]
    if (t == "-C" || t == "--work-tree") { seg_dir = combine(seg_dir, toks[i + 1]); i += 2; continue }
    if (t ~ /^-C./) { seg_dir = combine(seg_dir, substr(t, 3)); i++; continue }
    if (t ~ /^--work-tree=/) { seg_dir = combine(seg_dir, substr(t, 13)); i++; continue }
    if (t == "-c" || t == "--git-dir" || t == "--namespace" || t == "--super-prefix" || t == "--config-env" || t == "--attr-source" || t == "--list-cmds") { i += 2; continue }
    if (t ~ /^-/) { i++; continue }
    break
  }
  if (i > nt) return
  sub_cmd = toks[i]
  if (sub_cmd == "tag") git_tag(toks, nt, i + 1)
  else if (sub_cmd == "push") git_push(toks, nt, i + 1)
  else if (sub_cmd == "reset") git_reset(toks, nt, i + 1)
  else if (sub_cmd == "clean") git_clean(toks, nt, i + 1)
  else if (sub_cmd == "rm") git_rm(toks, nt, i + 1)
}

function find_analyze(toks, nt, i,   t, nstart, starts, del, j, c, k) {
  i++
  while (i <= nt && toks[i] ~ /^-(H|L|P|D|O[0-9]*)$/) {
    if (toks[i] == "-D") i++
    i++
  }
  nstart = 0
  while (i <= nt) {
    t = toks[i]
    if (t ~ /^-/ || t == "(" || t == "!" || t == ",") break
    starts[++nstart] = t
    i++
  }
  del = 0
  for (j = i; j <= nt; j++) {
    t = toks[j]
    if (t == "-delete") del = 1
    if (t ~ /^-(exec|execdir|ok|okdir)$/ && j < nt) {
      c = cmd_name(toks[j + 1])
      if (c in RMCMD || c == "shred") del = 1
    }
  }
  if (!del) return
  if (nstart == 0) starts[++nstart] = "."
  for (k = 1; k <= nstart; k++) emit_delete("find", starts[k], 0)
}

function shell_analyze(w, toks, nt, i,   t, lt) {
  if (w == "pwsh" || w == "powershell") {
    for (i++; i <= nt; i++) {
      lt = tolower(toks[i])
      if (lt == "-c" || (length(lt) >= 4 && index("-command", lt) == 1)) {
        if (i < nt) enqueue(join_from(toks, i + 1, nt, 0), seg_dir)
        return
      }
      if (lt == "-file" || lt == "-f") return
    }
    return
  }
  for (i++; i <= nt; i++) {
    t = toks[i]
    if (t == "-o" || t == "+o" || t == "-O" || t == "+O") { i++; continue }
    if (t ~ /^-[A-Za-z]*c[A-Za-z]*$/) {
      if (i < nt) enqueue(toks[i + 1], seg_dir)
      return
    }
    if (t ~ /^[-+]/ && t != "-" && t != "--") continue
    return
  }
}

function cd_analyze(c, toks, nt, i,   kt, klc, is_sl) {
  is_sl = (c == "set-location" || c == "sl")
  for (i++; i <= nt; i++) {
    kt = toks[i]
    klc = tolower(kt)
    if (kt == "--") {
      if (i < nt) cur_dir = combine(cur_dir, toks[i + 1])
      return
    }
    if (is_sl && klc == "-stackname") { i++; continue }
    if (is_sl && klc ~ /^-path[=:].+$/) { cur_dir = combine(cur_dir, substr(kt, 7)); return }
    if (is_sl && klc ~ /^-literalpath[=:].+$/) { cur_dir = combine(cur_dir, substr(kt, 14)); return }
    if (kt ~ /^-/) continue
    cur_dir = combine(cur_dir, kt)
    return
  }
}

function analyze(seg,   toks, nt, i, t, w, c, is_ps, endopts, a, alc) {
  nt = tokenize(seg, toks)
  if (nt == 0) return
  seg_dir = cur_dir
  split_set = 0
  split_str = ""
  lookup_only = 0
  i = 1
  while (i <= nt) {
    t = toks[i]
    if (t ~ /^[A-Za-z_][A-Za-z0-9_]*=/) { i++; continue }
    if (t in KEYWORD) { i++; continue }
    w = cmd_name(t)
    if (w in WSHORT) {
      i = skip_wrapper(w, toks, nt, i)
      if (lookup_only) return
      if (split_set) {
        enqueue(split_str (i <= nt ? " " join_from(toks, i, nt, 1) : ""), seg_dir)
        return
      }
      continue
    }
    break
  }
  if (i > nt) return
  c = cmd_name(toks[i])

  if (c in SHELL || c == "pwsh" || c == "powershell") { shell_analyze(c, toks, nt, i); return }
  if (c == "eval") { if (i < nt) enqueue(join_from(toks, i + 1, nt, 0), seg_dir); return }
  if (c == "cd" || c == "pushd" || c == "chdir" || c == "set-location" || c == "sl") { cd_analyze(c, toks, nt, i); return }
  if (c == "git") { git_analyze(toks, nt, i); return }
  if (c == "find") { find_analyze(toks, nt, i); return }

  is_ps = (c in PSDEL)
  if (!(c in RMCMD) && !is_ps) return
  endopts = 0
  for (i++; i <= nt; i++) {
    a = toks[i]
    if (!endopts && a == "--") { endopts = 1; continue }
    if (is_ps) {
      alc = tolower(a)
      if (alc ~ /^-path[=:].+$/) a = substr(a, 7)
      else if (alc ~ /^-literalpath[=:].+$/) a = substr(a, 14)
    }
    if (!endopts && a ~ /^-/) continue
    emit_delete("rm", a, is_ps)
  }
}

{
  sub(/\r$/, "")
  buf = (NR == 1) ? $0 : buf "\n" $0
}

END {
  if (skip_input) exit
  if (buf ~ /[\001-\010\013\014\016-\037\177]/ || index(buf, "\r") > 0) fail_ask(MSG_CTRL)
  git_level = 0
  qhead = 1
  qtail = 1
  work_cmd[1] = buf
  work_dir[1] = norm_path(base)
  work_depth[1] = 0
  while (qhead <= qtail) {
    cur_dir = work_dir[qhead]
    cur_depth = work_depth[qhead]
    wcmd = work_cmd[qhead]
    qhead++
    nseg = split_segments(wcmd, segs)
    sp = 0
    for (si = 1; si <= nseg; si++) {
      s = segs[si]
      if (s == OPEN) {
        sp++
        if (sp > MAXPAREN) fail_ask(MSG_NEST)
        dstack[sp] = cur_dir
        continue
      }
      if (s == CLOSE) {
        if (sp > 0) { cur_dir = dstack[sp]; sp-- }
        continue
      }
      analyze(s)
    }
  }
  if (git_level == 2) print "G|deny|" git_msg
  else if (git_level == 1) print "G|ask|" git_msg
  if (asked) print "A|" ask_msg
}
