#!/usr/bin/env pwsh
# Portable PowerShell PreToolUse safety guard for Flow (mirrors hooks/pre-tool-guard.sh).
# Denies Git tag mutation and deletion of incomplete specs, asks before destructive Git
# (force/delete push, reset --hard, clean), denies writes by read-only agents, and applies the
# Claude-only Agent model-role fallback when the Claude Mod is unloaded.
# Commands it cannot classify ($VAR commands, dynamic eval strings) are allowed.
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "lib/common.ps1")

$parsedArgs = Parse-FlowHookArgs -RawArgs $args -DefaultHarness "claude"
$Harness = $parsedArgs.Harness
$ProjectDir = $parsedArgs.ProjectDir

if ($Harness -eq "claude" -and -not [string]::IsNullOrEmpty($env:CURSOR_VERSION)) {
    [Console]::Out.WriteLine('{}')
    exit 0
}

$StdinPayload = Read-FlowStdinPayload

$PayloadCwd = ""
$DetectedProj = ""
$ToolName = ""
$AgentId = ""
$CmdLine = ""
$TargetPath = ""
$PayloadUnparsed = $false

$TargetKeys = @("TargetPath", "Path", "file_path", "TargetFile", "AbsolutePath", "target_file", "targetFile", "filepath", "target")
$IsNonEmptyString = { param($v) ($v -is [string]) -and $v.Length -gt 0 }

function Find-JsonValue([object]$Node, [string]$Key, [scriptblock]$Accept, [int]$Depth = 0) {
    if ($Depth -gt 64 -or $null -eq $Node -or $Node -is [string] -or $Node -is [ValueType]) { return $null }
    if ($Node -is [System.Collections.IList]) {
        foreach ($item in $Node) {
            $found = Find-JsonValue $item $Key $Accept ($Depth + 1)
            if ($null -ne $found) { return ,$found }
        }
        return $null
    }
    if ($Node -is [System.Management.Automation.PSCustomObject]) {
        foreach ($prop in $Node.PSObject.Properties) {
            if ($prop.Name -ceq $Key -and (& $Accept $prop.Value)) { return ,$prop.Value }
        }
        foreach ($prop in $Node.PSObject.Properties) {
            $found = Find-JsonValue $prop.Value $Key $Accept ($Depth + 1)
            if ($null -ne $found) { return ,$found }
        }
    }
    return $null
}

function Get-JsonString([object]$Root, [string[]]$Keys) {
    foreach ($key in $Keys) {
        $found = Find-JsonValue $Root $key $IsNonEmptyString
        if ($null -ne $found) { return [string]$found }
    }
    return ""
}

function Get-JsonFirstItem([object]$Root, [string]$Key) {
    $found = Find-JsonValue $Root $Key { param($v) ($v -is [System.Array]) -and $v.Count -gt 0 -and ($v[0] -is [string]) -and ([string]$v[0]).Length -gt 0 }
    if ($null -ne $found) { return [string]$found[0] }
    return ""
}

function ConvertTo-ShellWord([string]$Word) {
    if ($Word -match '^[A-Za-z0-9_@%+=:,./-]+$') { return $Word }
    return "'" + ($Word -replace "'", "'\''") + "'"
}

$Json = $null
$JsonOk = $false
if (-not [string]::IsNullOrWhiteSpace($StdinPayload)) {
    try {
        $Json = $StdinPayload | ConvertFrom-Json -ErrorAction Stop
        $JsonOk = $true
    } catch {
        $PayloadUnparsed = $true
    }
}

if ($JsonOk) {
    $call = Find-JsonValue $Json "toolCall" { param($v) ($v -is [System.Management.Automation.PSCustomObject]) -and ($v.PSObject.Properties.Name -ccontains "name") -and ($v.name -is [string]) -and ([string]$v.name).Length -gt 0 }
    $ToolName = if ($null -ne $call) { [string]$call.name } else { Get-JsonString $Json @("tool_name") }
    $CmdLine = Get-JsonString $Json @("CommandLine")
    if ([string]::IsNullOrEmpty($CmdLine)) {
        $cmdValue = Find-JsonValue $Json "command" { param($v) ((($v -is [string]) -and $v.Length -gt 0) -or (($v -is [System.Array]) -and $v.Count -gt 0 -and (@($v | Where-Object { $_ -isnot [string] }).Count -eq 0))) }
        if ($cmdValue -is [string]) {
            $CmdLine = $cmdValue
        } elseif ($null -ne $cmdValue) {
            $CmdLine = [string]::Join(" ", @($cmdValue | ForEach-Object { ConvertTo-ShellWord $_ }))
        }
    }
    $DetectedProj = Get-JsonFirstItem $Json "workspacePaths"
    if ([string]::IsNullOrEmpty($DetectedProj)) { $DetectedProj = Get-JsonFirstItem $Json "workspace_roots" }
    if ([string]::IsNullOrEmpty($DetectedProj)) { $DetectedProj = Get-JsonString $Json @("cwd", "workspaceRoot") }
    $DetectedProj = $DetectedProj -replace '\\', '/'
    $PayloadCwd = (Get-JsonString $Json @("cwd")) -replace '\\', '/'
    $TargetPath = (Get-JsonString $Json $TargetKeys) -replace '\\', '/'
    $AgentId = Get-JsonString $Json @("agentName", "agent_type", "subagent_type")
} elseif (-not [string]::IsNullOrWhiteSpace($StdinPayload)) {
    foreach ($pattern in @(
        '"workspacePaths"\s*:\s*\[\s*"([^"]+)"',
        '"workspace_roots"\s*:\s*\[\s*"([^"]+)"',
        '"cwd"\s*:\s*"([^"]+)"',
        '"workspaceRoot"\s*:\s*"([^"]+)"'
    )) {
        $mp = [regex]::Match($StdinPayload, $pattern)
        if ($mp.Success) {
            $DetectedProj = $mp.Groups[1].Value -replace '\\\\', '/'
            break
        }
    }
    $mCwd = [regex]::Match($StdinPayload, '"cwd"\s*:\s*"([^"]+)"')
    if ($mCwd.Success) { $PayloadCwd = $mCwd.Groups[1].Value -replace '\\\\', '/' }

    $mTool = [regex]::Match($StdinPayload, '"toolCall"\s*:\s*\{\s*"name"\s*:\s*"([^"]+)"')
    if (-not $mTool.Success) { $mTool = [regex]::Match($StdinPayload, '"tool_name"\s*:\s*"([^"]+)"') }
    if ($mTool.Success) { $ToolName = $mTool.Groups[1].Value }

    $mCmd = [regex]::Match($StdinPayload, '"CommandLine"\s*:\s*"((?:[^"\\]|\\.)*)"')
    if (-not $mCmd.Success) { $mCmd = [regex]::Match($StdinPayload, '"command"\s*:\s*"((?:[^"\\]|\\.)*)"') }
    if ($mCmd.Success) {
        $CmdLine = [regex]::Replace($mCmd.Groups[1].Value, '\\(["\\/ntr])', {
            param($m)
            switch -CaseSensitive ($m.Groups[1].Value) {
                'n' { "`n" }
                'r' { "`r" }
                't' { "`t" }
                default { $m.Groups[1].Value }
            }
        })
    }

    foreach ($key in $TargetKeys) {
        $mTp = [regex]::Match($StdinPayload, '"' + $key + '"\s*:\s*"([^"]+)"')
        if ($mTp.Success) {
            $TargetPath = ($mTp.Groups[1].Value -replace '\\\\', '/' -replace '\\', '/')
            break
        }
    }

    foreach ($pat in @('"agentName"\s*:\s*"([^"]+)"', '"agent_type"\s*:\s*"([^"]+)"', '"subagent_type"\s*:\s*"([^"]+)"')) {
        $mAg = [regex]::Match($StdinPayload, $pat)
        if ($mAg.Success) {
            $AgentId = $mAg.Groups[1].Value
            break
        }
    }
}

if ($ToolName -eq "delete_file" -and [string]::IsNullOrEmpty($TargetPath)) {
    $PayloadUnparsed = $true
}

if ([string]::IsNullOrEmpty($ProjectDir)) {
    if (-not [string]::IsNullOrEmpty($DetectedProj)) {
        $ProjectDir = $DetectedProj
    } elseif (-not [string]::IsNullOrEmpty($env:CURSOR_PROJECT_DIR)) {
        $ProjectDir = $env:CURSOR_PROJECT_DIR
    } elseif (-not [string]::IsNullOrEmpty($env:CLAUDE_PROJECT_DIR)) {
        $ProjectDir = $env:CLAUDE_PROJECT_DIR
    } else {
        $ProjectDir = (Get-Location).Path
    }
}

$BaseDir = $(if (-not [string]::IsNullOrWhiteSpace($PayloadCwd)) { $PayloadCwd } else { $ProjectDir }) -replace '\\', '/'
if (-not ($BaseDir.StartsWith('/') -or $BaseDir -match '^[A-Za-z]:(/|$)')) {
    try {
        $BaseDir = (Resolve-Path -LiteralPath $BaseDir).Path -replace '\\', '/'
    } catch {
        $BaseDir = (Get-Location).Path -replace '\\', '/'
    }
}

# --- Shell command analysis (mirrors hooks/lib/guard-shell.awk) ---

$GuardOpen = [string][char]1 + "("
$GuardClose = [string][char]1 + ")"
$GuardMaxQueue = 16
$GuardMaxDepth = 8
$GuardMaxParen = 32
$GuardMaxBrace = 64
$GuardMsgTag = "Flow safety guard: creating, deleting, or pushing Git tags is forbidden by Flow discipline."
$GuardMsgForce = "Flow safety guard: destructive Git force-push requires explicit user confirmation."
$GuardMsgPushDel = "Flow safety guard: destructive Git push (delete, mirror, or prune) requires explicit user confirmation."
$GuardMsgReset = "Flow safety guard: destructive git reset --hard requires explicit user confirmation."
$GuardMsgClean = "Flow safety guard: destructive git clean requires explicit user confirmation (use -n to preview)."
$GuardMsgNest = "Flow safety guard: command nesting exceeds what the guard can inspect; confirm before running."
$GuardMsgCtrl = "Flow safety guard: command contains control characters the guard cannot inspect; confirm before running."
$GuardMsgBrace = "Flow safety guard: brace expansion exceeds what the guard can inspect; confirm before running."
$GuardKeywords = @("!", "{", "}", "if", "then", "else", "elif", "do", "while", "until")
$GuardShells = @("sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish")
$GuardRmCommands = @("rm", "rmdir", "unlink")
$GuardPsDelete = @("remove-item", "ri", "del", "rd", "erase")
$GuardEscapable = ' ' + "`t" + '"' + "'" + '\;&|<>()`$'
$GuardWrappers = @{
    "env" = @{ Short = "uCS"; Long = @("--unset", "--chdir", "--split-string"); Pos = 0 }
    "nice" = @{ Short = "n"; Long = @("--adjustment"); Pos = 0 }
    "time" = @{ Short = "of"; Long = @("--output", "--format"); Pos = 0 }
    "timeout" = @{ Short = "sk"; Long = @("--signal", "--kill-after"); Pos = 1 }
    "sudo" = @{ Short = "ughpCDrtUTR"; Long = @("--user", "--group", "--host", "--prompt", "--close-from", "--chdir", "--role", "--type", "--other-user", "--command-timeout", "--chroot"); Pos = 0 }
    "doas" = @{ Short = "uC"; Long = @(); Pos = 0 }
    "stdbuf" = @{ Short = "ioe"; Long = @("--input", "--output", "--error"); Pos = 0 }
    "xargs" = @{ Short = "InLPsdEa"; Long = @("--arg-file", "--delimiter", "--max-args", "--max-procs", "--max-chars", "--process-slot-var"); Pos = 0 }
    "exec" = @{ Short = "a"; Long = @(); Pos = 0 }
    "command" = @{ Short = ""; Long = @(); Pos = 0 }
    "builtin" = @{ Short = ""; Long = @(); Pos = 0 }
    "nohup" = @{ Short = ""; Long = @(); Pos = 0 }
}

function Set-GuardAsk([string]$Message) {
    if (-not $script:GuardAsked) {
        $script:GuardAsked = $true
        $script:GuardAskMsg = $Message
    }
}

function Set-GuardGitVerdict([int]$Level, [string]$Message) {
    if ($Level -gt $script:GuardGitLevel) {
        $script:GuardGitLevel = $Level
        $script:GuardGitMsg = $Message
    }
}

function Get-GuardCommandName([string]$Word) {
    $name = $Word -replace '\\', '/'
    $name = $name.Substring($name.LastIndexOf('/') + 1).ToLowerInvariant()
    if ($name.EndsWith(".exe")) { $name = $name.Substring(0, $name.Length - 4) }
    return $name
}

function Test-GuardAbsolutePath([string]$PathText) {
    return ($PathText.StartsWith('/') -or $PathText -match '^[A-Za-z]:(/|$)')
}

function ConvertTo-GuardNormalPath([string]$PathText) {
    $work = ($PathText -replace '\\', '/') -replace "`n", ' '
    $lead = ""
    if ($work -match '^[A-Za-z]:') {
        $lead = $work.Substring(0, 1).ToUpperInvariant() + ":"
        $work = $work.Substring(2)
    }
    $isAbs = $work.StartsWith('/')
    $stack = [System.Collections.Generic.List[string]]::new()
    foreach ($comp in $work.Split('/')) {
        if ($comp -eq '' -or $comp -eq '.') { continue }
        if ($comp -eq '..') {
            if ($stack.Count -gt 0 -and $stack[$stack.Count - 1] -ne '..') { $stack.RemoveAt($stack.Count - 1); continue }
            if ($isAbs -or $lead -ne '') { continue }
        }
        $stack.Add($comp)
    }
    $joined = [string]::Join('/', $stack)
    if ($lead -ne '') { return "$lead/$joined" }
    if ($isAbs) { return "/$joined" }
    if ($joined -eq '') { return '.' }
    return $joined
}

function Join-GuardPath([string]$Dir, [string]$Child) {
    $sub = $Child -replace '\\', '/'
    if ($sub -eq '~') { $sub = $HOME -replace '\\', '/' }
    elseif ($sub.StartsWith('~/')) { $sub = ($HOME -replace '\\', '/') + $sub.Substring(1) }
    if ((Test-GuardAbsolutePath $sub) -or [string]::IsNullOrEmpty($Dir)) { return ConvertTo-GuardNormalPath $sub }
    if ($sub -eq '' -or $sub -eq '.') { return ConvertTo-GuardNormalPath $Dir }
    return ConvertTo-GuardNormalPath "$Dir/$sub"
}

function Find-GuardClose([string]$Text, [int]$Start, [char]$OpenCh, [char]$CloseCh) {
    $n = $Text.Length
    $depth = 0
    $quote = [char]0
    for ($k = $Start; $k -lt $n; $k++) {
        $c = $Text[$k]
        if ($quote -ne [char]0) {
            if ($c -eq [char]'\' -and $quote -eq [char]'"') { $k++; continue }
            if ($c -eq $quote) { $quote = [char]0 }
            continue
        }
        if ($c -eq [char]'\') { $k++; continue }
        if (($c -eq [char]"'" -or $c -eq [char]'"') -and $OpenCh -ne [char]'`') { $quote = $c; continue }
        if ($OpenCh -eq [char]'`' -and $c -eq [char]'`' -and $depth -gt 0) { return $k }
        if ($c -eq $OpenCh) { $depth++; continue }
        if ($c -eq $CloseCh) {
            $depth--
            if ($depth -eq 0) { return $k }
        }
    }
    return $n - 1
}

function Split-GuardSegments([string]$Cmd) {
    $segs = [System.Collections.Generic.List[string]]::new()
    $cur = [System.Text.StringBuilder]::new()
    $pend = [System.Collections.Generic.List[object]]::new()
    $inSq = $false
    $inDq = $false
    $depth = 0
    $n = $Cmd.Length
    for ($i = 0; $i -lt $n; $i++) {
        $c = $Cmd[$i]
        if ($inSq) {
            [void]$cur.Append($c)
            if ($c -eq [char]"'") { $inSq = $false }
            continue
        }
        if ($inDq) {
            if ($c -eq [char]'\' -and $i + 1 -lt $n) { [void]$cur.Append($c).Append($Cmd[$i + 1]); $i++; continue }
            [void]$cur.Append($c)
            if ($c -eq [char]'"') { $inDq = $false }
            continue
        }
        if ($c -eq [char]'\' -and $i + 1 -lt $n) {
            if ($Cmd[$i + 1] -ne [char]"`n") { [void]$cur.Append($c).Append($Cmd[$i + 1]) }
            $i++
            continue
        }
        if ($c -eq [char]"'") { $inSq = $true; [void]$cur.Append($c); continue }
        if ($c -eq [char]'"') { $inDq = $true; [void]$cur.Append($c); continue }
        if ($c -eq [char]'#') {
            $cs = $cur.ToString()
            if ($cs.Length -eq 0 -or $cs.EndsWith(' ') -or $cs.EndsWith("`t")) {
                while ($i + 1 -lt $n -and $Cmd[$i + 1] -ne [char]"`n") { $i++ }
                continue
            }
        }
        if ($c -eq [char]'`') {
            $j = Find-GuardClose $Cmd $i '`' '`'
            [void]$cur.Append($Cmd.Substring($i, $j - $i + 1))
            $i = $j
            continue
        }
        if ($c -eq [char]'(') {
            if ([string]::IsNullOrWhiteSpace($cur.ToString())) {
                [void]$cur.Clear()
                $segs.Add($GuardOpen)
                $depth++
                continue
            }
            $j = Find-GuardClose $Cmd $i '(' ')'
            [void]$cur.Append($Cmd.Substring($i, $j - $i + 1))
            $i = $j
            continue
        }
        if ($c -eq [char]')') {
            if ($depth -gt 0) {
                $seg = $cur.ToString().Trim()
                if ($seg.Length -gt 0) { $segs.Add($seg) }
                [void]$cur.Clear()
                $segs.Add($GuardClose)
                $depth--
                continue
            }
            [void]$cur.Append($c)
            continue
        }
        if ($c -eq [char]'<' -and $i + 1 -lt $n -and $Cmd[$i + 1] -eq [char]'<') {
            if ($i + 2 -lt $n -and $Cmd[$i + 2] -eq [char]'<') {
                [void]$cur.Append('<<<')
                $i += 2
                continue
            }
            $i += 2
            $dash = $false
            if ($i -lt $n -and $Cmd[$i] -eq [char]'-') { $dash = $true; $i++ }
            while ($i -lt $n -and ($Cmd[$i] -eq [char]' ' -or $Cmd[$i] -eq [char]"`t")) { $i++ }
            $delim = [System.Text.StringBuilder]::new()
            while ($i -lt $n) {
                $dc = $Cmd[$i]
                if ((" `t`n;&|<>()").IndexOf($dc) -ge 0) { break }
                if ($dc -eq [char]"'" -or $dc -eq [char]'"') {
                    $i++
                    while ($i -lt $n -and $Cmd[$i] -ne $dc) { [void]$delim.Append($Cmd[$i]); $i++ }
                    $i++
                    continue
                }
                if ($dc -eq [char]'\') {
                    $i++
                    if ($i -lt $n) { [void]$delim.Append($Cmd[$i]) }
                    $i++
                    continue
                }
                [void]$delim.Append($dc)
                $i++
            }
            $i--
            if ($delim.Length -gt 0) { $pend.Add(@($delim.ToString(), $dash)) }
            [void]$cur.Append(' ')
            continue
        }
        if ($c -eq [char]"`n") {
            $seg = $cur.ToString().Trim()
            if ($seg.Length -gt 0) { $segs.Add($seg) }
            [void]$cur.Clear()
            foreach ($hd in $pend) {
                while ($i + 1 -lt $n) {
                    $eol = $Cmd.IndexOf([char]10, $i + 1)
                    if ($eol -ge 0) {
                        $line = $Cmd.Substring($i + 1, $eol - $i - 1)
                        $i = $eol
                    } else {
                        $line = $Cmd.Substring($i + 1)
                        $i = $n - 1
                    }
                    if ($hd[1]) { $line = $line.TrimStart([char]9) }
                    if ($line -ceq $hd[0]) { break }
                }
            }
            $pend.Clear()
            continue
        }
        if ($c -eq [char]'&') {
            $cs = $cur.ToString()
            if (($cs.Length -gt 0 -and ($cs[$cs.Length - 1] -eq [char]'<' -or $cs[$cs.Length - 1] -eq [char]'>')) -or ($i + 1 -lt $n -and $Cmd[$i + 1] -eq [char]'>')) {
                [void]$cur.Append($c)
                continue
            }
        }
        if ($c -eq [char]'|') {
            $cs = $cur.ToString()
            if ($cs.Length -gt 0 -and $cs[$cs.Length - 1] -eq [char]'>') {
                [void]$cur.Append($c)
                continue
            }
        }
        if ($c -eq [char]';' -or $c -eq [char]'|' -or $c -eq [char]'&') {
            $seg = $cur.ToString().Trim()
            if ($seg.Length -gt 0) { $segs.Add($seg) }
            [void]$cur.Clear()
            continue
        }
        [void]$cur.Append($c)
    }
    $seg = $cur.ToString().Trim()
    if ($seg.Length -gt 0) { $segs.Add($seg) }
    while ($depth -gt 0) { $segs.Add($GuardClose); $depth-- }
    return $segs.ToArray()
}

function Split-GuardTokens([string]$Seg) {
    $toks = [System.Collections.Generic.List[string]]::new()
    $tok = [System.Text.StringBuilder]::new()
    $hasTok = $false
    $quoted = $false
    $skip = $false
    $inSq = $false
    $inDq = $false
    $endTok = {
        if ($hasTok) {
            if ($skip) { $skip = $false } else { $toks.Add($tok.ToString()) }
        }
        [void]$tok.Clear()
        $hasTok = $false
        $quoted = $false
    }
    $n = $Seg.Length
    for ($i = 0; $i -lt $n; $i++) {
        $c = $Seg[$i]
        if ($inSq) {
            if ($c -eq [char]"'") { $inSq = $false } else { [void]$tok.Append($c) }
            continue
        }
        if ($inDq) {
            if ($c -eq [char]'"') {
                $inDq = $false
            } elseif ($c -eq [char]'\' -and $i + 1 -lt $n -and ('"\$`').IndexOf($Seg[$i + 1]) -ge 0) {
                [void]$tok.Append($Seg[$i + 1])
                $i++
            } else {
                [void]$tok.Append($c)
            }
            continue
        }
        if ($c -eq [char]' ' -or $c -eq [char]"`t" -or $c -eq [char]"`n") { . $endTok; continue }
        if ($c -eq [char]"'") { $inSq = $true; $hasTok = $true; $quoted = $true; continue }
        if ($c -eq [char]'"') { $inDq = $true; $hasTok = $true; $quoted = $true; continue }
        if ($c -eq [char]'\' -and $i + 1 -lt $n -and $GuardEscapable.IndexOf($Seg[$i + 1]) -ge 0) {
            [void]$tok.Append($Seg[$i + 1])
            $hasTok = $true
            $quoted = $true
            $i++
            continue
        }
        if ($c -eq [char]'(' -or $c -eq [char]'`') {
            $closeCh = if ($c -eq [char]'(') { [char]')' } else { [char]'`' }
            $j = Find-GuardClose $Seg $i $c $closeCh
            [void]$tok.Append($Seg.Substring($i, $j - $i + 1))
            $hasTok = $true
            $i = $j
            continue
        }
        if ($c -eq [char]'<' -or $c -eq [char]'>' -or ($c -eq [char]'&' -and $i + 1 -lt $n -and $Seg[$i + 1] -eq [char]'>')) {
            if ($hasTok -and -not $quoted -and $tok.ToString() -match '^[0-9]+$') {
                [void]$tok.Clear()
                $hasTok = $false
            } else {
                . $endTok
            }
            if (($c -eq [char]'<' -or $c -eq [char]'>') -and $i + 1 -lt $n -and $Seg[$i + 1] -eq [char]'(') {
                $i = Find-GuardClose $Seg ($i + 1) '(' ')'
                continue
            }
            $op = [string]$c
            while ($i + 1 -lt $n -and ('<>&|').IndexOf($Seg[$i + 1]) -ge 0) { $i++; $op += $Seg[$i] }
            if ($op.EndsWith('&') -and $i + 1 -lt $n -and ('0123456789-').IndexOf($Seg[$i + 1]) -ge 0) {
                while ($i + 1 -lt $n -and ('0123456789-').IndexOf($Seg[$i + 1]) -ge 0) { $i++ }
                continue
            }
            $skip = $true
            continue
        }
        [void]$tok.Append($c)
        $hasTok = $true
    }
    . $endTok
    return $toks.ToArray()
}

function Expand-GuardBraces([string]$Token, [bool]$IsPsDelete) {
    $out = [System.Collections.Generic.List[string]]::new()
    $queue = [System.Collections.Generic.Queue[string]]::new()
    $queue.Enqueue($Token)
    $count = 1
    while ($queue.Count -gt 0) {
        $cur = $queue.Dequeue()
        $m = [regex]::Match($cur, '[{][^{}]*,[^{}]*[}]')
        if ($m.Success) {
            $pre = $cur.Substring(0, $m.Index)
            $post = $cur.Substring($m.Index + $m.Length)
            foreach ($opt in $m.Value.Substring(1, $m.Length - 2).Split(',')) {
                if ($count -ge $GuardMaxBrace) { Set-GuardAsk $GuardMsgBrace; break }
                $queue.Enqueue("$pre$opt$post")
                $count++
            }
        } elseif ($IsPsDelete -and $cur.Contains(',')) {
            foreach ($part in $cur.Split(',')) {
                if ($part -ne '') { $out.Add($part) }
            }
        } else {
            $out.Add($cur)
        }
    }
    return $out.ToArray()
}

function Add-GuardDelete([string]$Kind, [string]$Raw, [bool]$IsPsDelete) {
    foreach ($cand in @(Expand-GuardBraces $Raw $IsPsDelete)) {
        if ($cand -ne '') { $script:GuardFindings.Add("D|$($Kind)|" + (Join-GuardPath $script:GuardSegDir $cand)) }
    }
}

function Add-GuardWork([string]$Command, [string]$Dir) {
    if ($script:GuardWork.Count -ge $GuardMaxQueue -or $script:GuardCurDepth + 1 -gt $GuardMaxDepth) {
        Set-GuardAsk $GuardMsgNest
        return
    }
    $script:GuardWork.Add(@{ Cmd = $Command; Dir = $Dir; Depth = $script:GuardCurDepth + 1 })
}

function Join-GuardTokens([string[]]$Toks, [int]$From, [bool]$Quote) {
    $parts = [System.Collections.Generic.List[string]]::new()
    for ($k = $From; $k -lt $Toks.Count; $k++) {
        if ($Quote) { $parts.Add("'" + ($Toks[$k] -replace "'", "'\''") + "'") } else { $parts.Add($Toks[$k]) }
    }
    return [string]::Join(' ', $parts)
}

function Set-GuardWrapperOption([string]$Wrapper, [string]$Name, [string]$Value) {
    if (($Wrapper -eq "env" -and ($Name -ceq "-C" -or $Name -ceq "--chdir")) -or ($Wrapper -eq "sudo" -and ($Name -ceq "-D" -or $Name -ceq "--chdir"))) {
        $script:GuardSegDir = Join-GuardPath $script:GuardSegDir $Value
    }
    if ($Wrapper -eq "env" -and ($Name -ceq "-S" -or $Name -ceq "--split-string")) {
        $script:GuardSplitSet = $true
        $script:GuardSplitStr = $Value
    }
}

function Skip-GuardWrapper([string]$Wrapper, [string[]]$Toks, [int]$Index) {
    $spec = $GuardWrappers[$Wrapper]
    $shortArgs = [string]$spec.Short
    $longArgs = @($spec.Long)
    $pos = [int]$spec.Pos
    $n = $Toks.Count
    $i = $Index + 1
    while ($i -lt $n) {
        $t = $Toks[$i]
        if ($t -ceq '--') { $i++; break }
        if (($Wrapper -eq "env" -or $Wrapper -eq "sudo") -and $t -cmatch '^[A-Za-z_][A-Za-z0-9_]*=') { $i++; continue }
        if ($Wrapper -eq "env" -and $t -ceq '-') { $i++; continue }
        if ($t.StartsWith('--') -and $t.Length -gt 2) {
            $eq = $t.IndexOf([char]'=')
            $name = if ($eq -ge 0) { $t.Substring(0, $eq) } else { $t }
            if ($longArgs -ccontains $name) {
                if ($eq -ge 0) {
                    $val = $t.Substring($eq + 1)
                } else {
                    $i++
                    $val = if ($i -lt $n) { $Toks[$i] } else { '' }
                }
                Set-GuardWrapperOption $Wrapper $name $val
            }
            $i++
            continue
        }
        if ($t.Length -ge 2 -and $t.StartsWith('-')) {
            for ($k = 1; $k -lt $t.Length; $k++) {
                $ch = $t[$k]
                if ($Wrapper -eq "command" -and ($ch -ceq [char]'v' -or $ch -ceq [char]'V')) { $script:GuardLookupOnly = $true }
                if ($shortArgs.IndexOf($ch) -ge 0) {
                    $val = $t.Substring($k + 1)
                    if ($val -eq '') {
                        $i++
                        $val = if ($i -lt $n) { $Toks[$i] } else { '' }
                    }
                    Set-GuardWrapperOption $Wrapper ('-' + $ch) $val
                    break
                }
            }
            $i++
            continue
        }
        if ($pos -gt 0) { $pos--; $i++; continue }
        break
    }
    while ($pos -gt 0 -and $i -lt $n) { $pos--; $i++ }
    return $i
}

function Test-GuardLongAbbrev([string]$Arg, [string]$Full, [int]$MinLength) {
    $name = $Arg
    $eq = $name.IndexOf([char]'=')
    if ($eq -ge 0) { $name = $name.Substring(0, $eq) }
    return ($name.Length -ge $MinLength -and $Full.StartsWith($name, [System.StringComparison]::Ordinal))
}

function Test-GuardGitTag([string[]]$Toks, [int]$Start) {
    $listMode = $false
    $create = $false
    for ($i = $Start; $i -lt $Toks.Count; $i++) {
        $a = $Toks[$i]
        if ($a -ceq '-l' -or $a -ceq '--list' -or $a -ceq '-v' -or $a -ceq '--verify' -or $a -cmatch '^--(contains|no-contains|merged|no-merged|points-at)(=|$)') {
            $listMode = $true
        } elseif ($a -cmatch '^(-n[0-9]*|-i|--ignore-case|--no-column|--omit-empty|--sort=.*|--format=.*|--column(=.*)?|--color(=.*)?)$') {
            continue
        } else {
            $create = $true
        }
    }
    if ($create -and -not $listMode) { Set-GuardGitVerdict 2 $GuardMsgTag }
}

function Test-GuardGitPush([string[]]$Toks, [int]$Start) {
    $positional = [System.Collections.Generic.List[string]]::new()
    $n = $Toks.Count
    for ($i = $Start; $i -lt $n; $i++) {
        $a = $Toks[$i]
        if ($a.StartsWith('--') -and $a -cne '--') {
            if ((Test-GuardLongAbbrev $a '--tags' 4) -or (Test-GuardLongAbbrev $a '--follow-tags' 5)) { Set-GuardGitVerdict 2 $GuardMsgTag; continue }
            if ((Test-GuardLongAbbrev $a '--force-with-lease' 5) -or (Test-GuardLongAbbrev $a '--force-if-includes' 5)) { Set-GuardGitVerdict 1 $GuardMsgForce; continue }
            if ((Test-GuardLongAbbrev $a '--delete' 4) -or (Test-GuardLongAbbrev $a '--mirror' 4) -or (Test-GuardLongAbbrev $a '--prune' 5)) { Set-GuardGitVerdict 1 $GuardMsgPushDel; continue }
            if ($a -cmatch '^--(push-option|repo|receive-pack|exec)$') { $i++ }
            continue
        }
        if ($a -cmatch '^-[A-Za-z0-9]') {
            for ($k = 1; $k -lt $a.Length; $k++) {
                $ch = $a[$k]
                if ($ch -ceq [char]'f') { Set-GuardGitVerdict 1 $GuardMsgForce }
                if ($ch -ceq [char]'d') { Set-GuardGitVerdict 1 $GuardMsgPushDel }
                if ($ch -ceq [char]'o') {
                    if ($k -eq $a.Length - 1) { $i++ }
                    break
                }
            }
            continue
        }
        if ($a -ceq '--') { continue }
        $positional.Add($a)
    }
    for ($k = 0; $k -lt $positional.Count; $k++) {
        $a = $positional[$k]
        if ($a.StartsWith('+')) { Set-GuardGitVerdict 1 $GuardMsgForce }
        if ($a -cmatch '^:.') { Set-GuardGitVerdict 1 $GuardMsgPushDel }
        if ($a -cmatch '(^|[+:])refs/tags/') { Set-GuardGitVerdict 2 $GuardMsgTag }
        if ($k -gt 0 -and $a -ceq 'tag' -and $k -lt $positional.Count - 1) { Set-GuardGitVerdict 2 $GuardMsgTag }
    }
}

function Test-GuardGitReset([string[]]$Toks, [int]$Start) {
    for ($i = $Start; $i -lt $Toks.Count; $i++) {
        if ($Toks[$i] -ceq '--') { break }
        if (Test-GuardLongAbbrev $Toks[$i] '--hard' 4) { Set-GuardGitVerdict 1 $GuardMsgReset }
    }
}

function Test-GuardGitClean([string[]]$Toks, [int]$Start) {
    $dry = $false
    $n = $Toks.Count
    for ($i = $Start; $i -lt $n; $i++) {
        $a = $Toks[$i]
        if ($a -ceq '--') { break }
        if ($a.StartsWith('--')) {
            if (Test-GuardLongAbbrev $a '--no-dry-run' 6) { $dry = $false }
            elseif (Test-GuardLongAbbrev $a '--dry-run' 3) { $dry = $true }
            elseif ((Test-GuardLongAbbrev $a '--exclude' 3) -and $a.IndexOf([char]'=') -lt 0) { $i++ }
            continue
        }
        if ($a -cmatch '^-.') {
            for ($k = 1; $k -lt $a.Length; $k++) {
                $ch = $a[$k]
                if ($ch -ceq [char]'n') { $dry = $true }
                if ($ch -ceq [char]'e') {
                    if ($k -eq $a.Length - 1) { $i++ }
                    break
                }
            }
        }
    }
    if (-not $dry) { Set-GuardGitVerdict 1 $GuardMsgClean }
}

function Test-GuardGitRm([string[]]$Toks, [int]$Start) {
    for ($k = $Start; $k -lt $Toks.Count; $k++) {
        if ($Toks[$k] -ceq '--') { break }
        if ($Toks[$k] -ceq '--cached' -or $Toks[$k] -ceq '-n' -or $Toks[$k] -ceq '--dry-run') { return }
    }
    $endOpts = $false
    for ($i = $Start; $i -lt $Toks.Count; $i++) {
        $a = $Toks[$i]
        if (-not $endOpts -and $a -ceq '--') { $endOpts = $true; continue }
        if (-not $endOpts -and $a.StartsWith('-')) { continue }
        Add-GuardDelete "rm" $a $false
    }
}

function Test-GuardGit([string[]]$Toks, [int]$Index) {
    $n = $Toks.Count
    $i = $Index + 1
    while ($i -lt $n) {
        $t = $Toks[$i]
        if ($t -ceq '-C' -or $t -ceq '--work-tree') {
            if ($i + 1 -lt $n) { $script:GuardSegDir = Join-GuardPath $script:GuardSegDir $Toks[$i + 1] }
            $i += 2
            continue
        }
        if ($t -cmatch '^-C.') { $script:GuardSegDir = Join-GuardPath $script:GuardSegDir $t.Substring(2); $i++; continue }
        if ($t -cmatch '^--work-tree=') { $script:GuardSegDir = Join-GuardPath $script:GuardSegDir $t.Substring(12); $i++; continue }
        if (@('-c', '--git-dir', '--namespace', '--super-prefix', '--config-env', '--attr-source', '--list-cmds') -ccontains $t) { $i += 2; continue }
        if ($t.StartsWith('-')) { $i++; continue }
        break
    }
    if ($i -ge $n) { return }
    $subCmd = $Toks[$i]
    if ($subCmd -ceq 'tag') { Test-GuardGitTag $Toks ($i + 1) }
    elseif ($subCmd -ceq 'push') { Test-GuardGitPush $Toks ($i + 1) }
    elseif ($subCmd -ceq 'reset') { Test-GuardGitReset $Toks ($i + 1) }
    elseif ($subCmd -ceq 'clean') { Test-GuardGitClean $Toks ($i + 1) }
    elseif ($subCmd -ceq 'rm') { Test-GuardGitRm $Toks ($i + 1) }
}

function Test-GuardFind([string[]]$Toks, [int]$Index) {
    $n = $Toks.Count
    $i = $Index + 1
    while ($i -lt $n -and $Toks[$i] -cmatch '^-(H|L|P|D|O[0-9]*)$') {
        if ($Toks[$i] -ceq '-D') { $i++ }
        $i++
    }
    $starts = [System.Collections.Generic.List[string]]::new()
    while ($i -lt $n) {
        $t = $Toks[$i]
        if ($t.StartsWith('-') -or $t -ceq '(' -or $t -ceq '!' -or $t -ceq ',') { break }
        $starts.Add($t)
        $i++
    }
    $del = $false
    for ($j = $i; $j -lt $n; $j++) {
        $t = $Toks[$j]
        if ($t -ceq '-delete') { $del = $true }
        if ($t -cmatch '^-(exec|execdir|ok|okdir)$' -and $j + 1 -lt $n) {
            $c = Get-GuardCommandName $Toks[$j + 1]
            if ($GuardRmCommands -contains $c -or $c -eq 'shred') { $del = $true }
        }
    }
    if (-not $del) { return }
    if ($starts.Count -eq 0) { $starts.Add('.') }
    foreach ($s in $starts) { Add-GuardDelete "find" $s $false }
}

function Test-GuardShell([string]$Shell, [string[]]$Toks, [int]$Index) {
    $n = $Toks.Count
    if ($Shell -eq 'pwsh' -or $Shell -eq 'powershell') {
        for ($i = $Index + 1; $i -lt $n; $i++) {
            $lt = $Toks[$i].ToLowerInvariant()
            if ($lt -eq '-c' -or ($lt.Length -ge 4 -and '-command'.StartsWith($lt, [System.StringComparison]::Ordinal))) {
                if ($i + 1 -lt $n) { Add-GuardWork (Join-GuardTokens $Toks ($i + 1) $false) $script:GuardSegDir }
                return
            }
            if ($lt -eq '-file' -or $lt -eq '-f') { return }
        }
        return
    }
    for ($i = $Index + 1; $i -lt $n; $i++) {
        $t = $Toks[$i]
        if (@('-o', '+o', '-O', '+O') -ccontains $t) { $i++; continue }
        if ($t -cmatch '^-[A-Za-z]*c[A-Za-z]*$') {
            if ($i + 1 -lt $n) { Add-GuardWork $Toks[$i + 1] $script:GuardSegDir }
            return
        }
        if (($t.StartsWith('-') -or $t.StartsWith('+')) -and $t -cne '-' -and $t -cne '--') { continue }
        return
    }
}

function Set-GuardCurrentDir([string]$Command, [string[]]$Toks, [int]$Index) {
    $isSl = ($Command -eq 'set-location' -or $Command -eq 'sl')
    $n = $Toks.Count
    for ($i = $Index + 1; $i -lt $n; $i++) {
        $kt = $Toks[$i]
        $klc = $kt.ToLowerInvariant()
        if ($kt -ceq '--') {
            if ($i + 1 -lt $n) { $script:GuardCurDir = Join-GuardPath $script:GuardCurDir $Toks[$i + 1] }
            return
        }
        if ($isSl -and $klc -eq '-stackname') { $i++; continue }
        if ($isSl -and $klc -match '^-path[=:].+$') { $script:GuardCurDir = Join-GuardPath $script:GuardCurDir $kt.Substring(6); return }
        if ($isSl -and $klc -match '^-literalpath[=:].+$') { $script:GuardCurDir = Join-GuardPath $script:GuardCurDir $kt.Substring(13); return }
        if ($kt.StartsWith('-')) { continue }
        $script:GuardCurDir = Join-GuardPath $script:GuardCurDir $kt
        return
    }
}

function Invoke-GuardSegment([string]$Seg) {
    $toks = @(Split-GuardTokens $Seg)
    $nt = $toks.Count
    if ($nt -eq 0) { return }
    $script:GuardSegDir = $script:GuardCurDir
    $script:GuardSplitSet = $false
    $script:GuardSplitStr = ''
    $script:GuardLookupOnly = $false
    $i = 0
    while ($i -lt $nt) {
        $t = $toks[$i]
        if ($t -cmatch '^[A-Za-z_][A-Za-z0-9_]*=') { $i++; continue }
        if ($GuardKeywords -ccontains $t) { $i++; continue }
        $w = Get-GuardCommandName $t
        if ($GuardWrappers.ContainsKey($w)) {
            $i = Skip-GuardWrapper $w $toks $i
            if ($script:GuardLookupOnly) { return }
            if ($script:GuardSplitSet) {
                $rest = if ($i -lt $nt) { ' ' + (Join-GuardTokens $toks $i $true) } else { '' }
                Add-GuardWork ($script:GuardSplitStr + $rest) $script:GuardSegDir
                return
            }
            continue
        }
        break
    }
    if ($i -ge $nt) { return }
    $c = Get-GuardCommandName $toks[$i]

    if ($GuardShells -contains $c -or $c -eq 'pwsh' -or $c -eq 'powershell') { Test-GuardShell $c $toks $i; return }
    if ($c -eq 'eval') {
        if ($i + 1 -lt $nt) { Add-GuardWork (Join-GuardTokens $toks ($i + 1) $false) $script:GuardSegDir }
        return
    }
    if (@('cd', 'pushd', 'chdir', 'set-location', 'sl') -contains $c) { Set-GuardCurrentDir $c $toks $i; return }
    if ($c -eq 'git') { Test-GuardGit $toks $i; return }
    if ($c -eq 'find') { Test-GuardFind $toks $i; return }

    $isPs = ($GuardPsDelete -contains $c)
    if (-not ($GuardRmCommands -contains $c) -and -not $isPs) { return }
    $endOpts = $false
    for ($i = $i + 1; $i -lt $nt; $i++) {
        $a = $toks[$i]
        if (-not $endOpts -and $a -ceq '--') { $endOpts = $true; continue }
        if ($isPs) {
            $alc = $a.ToLowerInvariant()
            if ($alc -match '^-path[=:].+$') { $a = $a.Substring(6) }
            elseif ($alc -match '^-literalpath[=:].+$') { $a = $a.Substring(13) }
        }
        if (-not $endOpts -and $a.StartsWith('-')) { continue }
        Add-GuardDelete "rm" $a $isPs
    }
}

function Invoke-GuardAnalysis([string]$Command, [string]$Base) {
    $script:GuardFindings = [System.Collections.Generic.List[string]]::new()
    $script:GuardWork = [System.Collections.Generic.List[object]]::new()
    $script:GuardAsked = $false
    $script:GuardAskMsg = ''
    $script:GuardGitLevel = 0
    $script:GuardGitMsg = ''
    $text = ($Command -replace "`r`n", "`n") -replace "`r$", ''
    if ($text -match '[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\r]') { Set-GuardAsk $GuardMsgCtrl }
    $script:GuardWork.Add(@{ Cmd = $text; Dir = (ConvertTo-GuardNormalPath $Base); Depth = 0 })
    $head = 0
    while ($head -lt $script:GuardWork.Count) {
        $item = $script:GuardWork[$head]
        $head++
        $script:GuardCurDir = [string]$item.Dir
        $script:GuardCurDepth = [int]$item.Depth
        $dirStack = [System.Collections.Generic.List[string]]::new()
        foreach ($seg in @(Split-GuardSegments ([string]$item.Cmd))) {
            if ($seg -ceq $GuardOpen) {
                $dirStack.Add($script:GuardCurDir)
                if ($dirStack.Count -gt $GuardMaxParen) { Set-GuardAsk $GuardMsgNest }
                continue
            }
            if ($seg -ceq $GuardClose) {
                if ($dirStack.Count -gt 0) {
                    $script:GuardCurDir = $dirStack[$dirStack.Count - 1]
                    $dirStack.RemoveAt($dirStack.Count - 1)
                }
                continue
            }
            Invoke-GuardSegment $seg
        }
    }
    if ($script:GuardGitLevel -eq 2) { $script:GuardFindings.Add("G|deny|$($script:GuardGitMsg)") }
    elseif ($script:GuardGitLevel -eq 1) { $script:GuardFindings.Add("G|ask|$($script:GuardGitMsg)") }
    if ($script:GuardAsked) { $script:GuardFindings.Add("A|$($script:GuardAskMsg)") }
    return $script:GuardFindings.ToArray()
}

# --- Spec deletion checks ---

function Get-GuardFrontmatterState([string]$File) {
    $lines = @(Get-Content -LiteralPath $File -Encoding UTF8)
    if ($lines.Count -eq 0 -or $lines[0].Trim() -ne "---") { return "" }
    for ($idx = 1; $idx -lt $lines.Count; $idx++) {
        if ($lines[$idx].Trim() -eq "---") { break }
        if ($lines[$idx] -match '^state:\s*(.+)$') { return ($Matches[1] -replace '\s+#.*$', '').Trim().Trim('"').Trim("'") }
    }
    return ""
}

function Test-IncompleteSpecDir([string]$SpecRoot) {
    $rootSpec = Join-Path $SpecRoot "spec.md"
    if (-not (Test-Path -LiteralPath $rootSpec -PathType Leaf)) { return $false }
    $lines = @(Get-Content -LiteralPath $rootSpec -Encoding UTF8)
    $st = ""
    $lrc = ""
    if ($lines.Count -gt 0 -and $lines[0].Trim() -eq "---") {
        for ($idx = 1; $idx -lt $lines.Count; $idx++) {
            $ln = $lines[$idx]
            if ($ln.Trim() -eq "---") { break }
            if ($ln -match '^state:\s*(.+)$') { $st = ($Matches[1] -replace '\s+#.*$', '').Trim().Trim('"').Trim("'") }
            if ($ln -match '^last_reviewed_commit:\s*(.+)$') { $lrc = ($Matches[1] -replace '\s+#.*$', '').Trim().Trim('"').Trim("'") }
        }
    }
    if ($st -ne "completed" -or [string]::IsNullOrEmpty($lrc) -or $lrc -eq "null") { return $true }
    $chDirRoot = Join-Path $SpecRoot "chapters"
    $chDirs = @()
    if (Test-Path -LiteralPath $chDirRoot -PathType Container) {
        $chDirs = @(Get-ChildItem -LiteralPath $chDirRoot -Filter "ch*" -Directory -ErrorAction SilentlyContinue)
        foreach ($chDir in $chDirs) {
            $chSpec = Join-Path $chDir.FullName "spec.md"
            if (-not (Test-Path -LiteralPath $chSpec -PathType Leaf)) { return $true }
            if ((Get-GuardFrontmatterState $chSpec) -notin @("completed", "deferred", "skipped")) { return $true }
        }
    }
    $taskDirs = @(Join-Path $SpecRoot "tasks") + @($chDirs | ForEach-Object { Join-Path $_.FullName "tasks" })
    foreach ($taskDir in $taskDirs) {
        if (-not (Test-Path -LiteralPath $taskDir -PathType Container)) { continue }
        foreach ($taskFile in @(Get-ChildItem -LiteralPath $taskDir -Filter "*.md" -File -ErrorAction SilentlyContinue)) {
            if ($taskFile.Name -eq "index.md") { continue }
            if ((Get-GuardFrontmatterState $taskFile.FullName) -notin @("completed", "closed", "deferred", "skipped")) { return $true }
        }
    }
    return $false
}

function Test-GuardHasGlob([string]$Text) {
    return $Text.IndexOfAny([char[]]@('*', '?', '[')) -ge 0
}

function Test-GuardCompMatch([string]$Pattern, [string]$Name) {
    if ($Name.StartsWith('.') -and -not $Pattern.StartsWith('.')) { return $false }
    if (Test-GuardHasGlob $Pattern) {
        try { return ($Name -clike $Pattern) } catch { return $false }
    }
    return ($Name -ceq $Pattern)
}

function Get-GuardBundleRoots([string]$Root) {
    $roots = [System.Collections.Generic.List[string]]::new()
    $roots.Add(".agents/bundles")
    $roots.Add("_agents/bundles")
    foreach ($stateRel in @(".agents/setup-state.json", "_agents/setup-state.json")) {
        $br = Read-FlowSetupField -JsonFile "$Root/$stateRel" -FieldName "bundle_root"
        if ([string]::IsNullOrEmpty($br)) { continue }
        $br = ($br -replace '\\', '/').Trim('/')
        if ($br -eq '' -or $br -eq '.' -or ("/$br/").Contains('/../') -or $br.Contains(' ') -or $br -match '^[A-Za-z]:') { continue }
        $roots.Add($br)
    }
    return $roots.ToArray()
}

function Get-GuardMainWorktree([string]$Root) {
    if (-not (Test-Path -LiteralPath "$Root/.git" -PathType Leaf)) { return "" }
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { return "" }
    try {
        $gcom = (& git -C $Root rev-parse --path-format=absolute --git-common-dir 2>$null | Select-Object -First 1)
    } catch {
        return ""
    }
    if ([string]::IsNullOrWhiteSpace($gcom)) { return "" }
    return ((Split-Path -Parent ([string]$gcom).Trim()) -replace '\\', '/')
}

function Find-GuardIncompleteUnderRoot([string]$Root, [string]$Rel) {
    $relParts = @($Rel.Split('/'))
    foreach ($bundle in @(Get-GuardBundleRoots $Root)) {
        $specParts = @("$bundle/specs".Split('/'))
        $common = [Math]::Min($relParts.Count, $specParts.Count)
        $matched = $true
        for ($k = 0; $k -lt $common; $k++) {
            if (-not (Test-GuardCompMatch $relParts[$k] $specParts[$k])) { $matched = $false; break }
        }
        if (-not $matched) { continue }
        $fid = '*'
        if ($relParts.Count -gt $specParts.Count) {
            $extra = $relParts.Count - $specParts.Count
            if ($extra -gt 2) { continue }
            $fid = $relParts[$specParts.Count]
            if ($extra -eq 2 -and -not (Test-GuardCompMatch $relParts[$specParts.Count + 1] "spec.md")) { continue }
        }
        $specsDir = "$Root/$bundle/specs"
        if (-not (Test-Path -LiteralPath $specsDir -PathType Container)) {
            if (Test-Path -LiteralPath ("$Root/" + $bundle.Split('/')[0])) { continue }
            $mainWt = Get-GuardMainWorktree $Root
            if ([string]::IsNullOrEmpty($mainWt) -or -not (Test-Path -LiteralPath "$mainWt/$bundle/specs" -PathType Container)) { continue }
            $specsDir = "$mainWt/$bundle/specs"
        }
        if (Test-GuardHasGlob $fid) {
            foreach ($specDir in @(Get-ChildItem -LiteralPath $specsDir -Directory -ErrorAction SilentlyContinue)) {
                if ((Test-GuardCompMatch $fid $specDir.Name) -and (Test-IncompleteSpecDir $specDir.FullName)) { return $specDir.Name }
            }
        } elseif (Test-IncompleteSpecDir "$specsDir/$fid") {
            return $fid
        }
    }
    return ""
}

# Returns the flow id when deleting normalized absolute path $Target removes an incomplete spec,
# its spec.md, or an ancestor directory of a spec bundle (specs/, bundles/, .agents/, _agents/).
function Find-GuardIncompleteSpecForDelete([string]$Target) {
    $literal = [System.Collections.Generic.List[string]]::new()
    $globbed = $false
    foreach ($comp in $Target.Split('/')) {
        if (Test-GuardHasGlob $comp) { $globbed = $true; break }
        $literal.Add($comp)
    }
    if ($globbed) {
        $anc = [string]::Join('/', $literal)
    } else {
        $cut = $Target.LastIndexOf('/')
        $anc = if ($cut -ge 0) { $Target.Substring(0, $cut) } else { '' }
    }
    while ($anc -ne '' -and $anc.Contains('/')) {
        $hit = Find-GuardIncompleteUnderRoot $anc $Target.Substring($anc.Length + 1)
        if ($hit -ne '') { return $hit }
        $anc = $anc.Substring(0, $anc.LastIndexOf('/'))
    }
    return ''
}

$Decision = "allow"
$Reason = ""

function Set-GuardDecision([string]$Level, [string]$Message) {
    if ($Level -eq "deny" -and $script:Decision -ne "deny") {
        $script:Decision = "deny"
        $script:Reason = $Message
    } elseif ($Level -eq "ask" -and $script:Decision -eq "allow") {
        $script:Decision = "ask"
        $script:Reason = $Message
    }
}

function Get-GuardSpecReason([string]$FlowId) {
    return "Flow safety guard: cannot delete or archive specs/$FlowId while chapters or tasks remain incomplete or unreviewed."
}

$ReadOnlyAgents = @("code-reviewer", "quality-reviewer", "researcher")
$ShortAgent = ($AgentId -split ':')[-1]
$MutatingTools = @("write_file", "write_to_file", "edit_file", "replace_file_content", "multi_replace_file_content", "delete_file", "notebook_edit", "apply_patch", "Write", "Edit", "MultiEdit", "NotebookEdit")

if ($ShortAgent -in $ReadOnlyAgents -and $MutatingTools -ccontains $ToolName) {
    Set-GuardDecision "deny" "Flow safety guard: read-only agent '$AgentId' is forbidden from mutating repository files."
}

if ($Decision -ne "deny" -and $ToolName -eq "delete_file" -and -not [string]::IsNullOrWhiteSpace($TargetPath)) {
    $delFid = Find-GuardIncompleteSpecForDelete (Join-GuardPath $BaseDir $TargetPath)
    if ($delFid -ne '') { Set-GuardDecision "deny" (Get-GuardSpecReason $delFid) }
}

if ($Decision -ne "deny" -and -not [string]::IsNullOrWhiteSpace($CmdLine)) {
    foreach ($finding in @(Invoke-GuardAnalysis $CmdLine $BaseDir)) {
        if ($Decision -eq "deny") { break }
        if ($finding.StartsWith("D|rm|")) {
            $fid = Find-GuardIncompleteSpecForDelete $finding.Substring(5)
            if ($fid -ne '') { Set-GuardDecision "deny" (Get-GuardSpecReason $fid) }
        } elseif ($finding.StartsWith("D|find|")) {
            $fid = Find-GuardIncompleteSpecForDelete $finding.Substring(7)
            if ($fid -ne '') { Set-GuardDecision "ask" "Flow safety guard: find would delete inside specs/$fid while chapters or tasks remain incomplete or unreviewed; confirm before running." }
        } elseif ($finding.StartsWith("G|deny|")) {
            Set-GuardDecision "deny" $finding.Substring(7)
        } elseif ($finding.StartsWith("G|ask|")) {
            Set-GuardDecision "ask" $finding.Substring(6)
        } elseif ($finding.StartsWith("A|")) {
            Set-GuardDecision "ask" $finding.Substring(2)
        }
    }
}

if ($Decision -eq "allow" -and $PayloadUnparsed -and $StdinPayload -match 'specs|[._]agents') {
    Set-GuardDecision "ask" "Flow safety guard: could not parse a tool payload that references Flow spec paths; confirm before running."
}

if ($Decision -eq "allow" -and $Harness -eq "claude" -and $env:CLAUDECODE -eq "1" -and [string]::IsNullOrEmpty($env:CODEX_THREAD_ID) -and [string]::IsNullOrEmpty($env:CODEX_CI) -and $env:FLOW_MOD_LOADED -ne "1" -and $ToolName -eq "Agent") {
    if ($StdinPayload -notmatch '"model"\s*:\s*"[^"]+"') {
        $Role = if ($AgentId -match 'plan-generator|prd-orchestrator') { "strong" } elseif ($AgentId -match 'researcher') { "light" } else { "standard" }
        $RoleFile = Join-Path $ProjectDir ".claude/agents/flow-model-${Role}.md"
        if (Test-Path -LiteralPath $RoleFile -PathType Leaf) {
            $rfRaw = Get-Content -LiteralPath $RoleFile -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
            $mm = [regex]::Match($rfRaw, '(?m)^model:\s*["'']?([^"''\r\n]+)')
            if ($mm.Success) {
                $roleModel = $mm.Groups[1].Value.Trim()
                if ($roleModel -and $roleModel -ne "inherit") {
                    $escModel = Escape-FlowJsonString -Value $roleModel
                    [Console]::Out.WriteLine("{`"hookSpecificOutput`":{`"hookEventName`":`"PreToolUse`",`"permissionDecision`":`"allow`",`"updatedInput`":{`"model`":`"$escModel`"}}}")
                    exit 0
                }
            }
        }
    }
}

$EscReason = Escape-FlowJsonString -Value (Strip-FlowXmlTags -Text $Reason)

switch -Regex ($Harness) {
    '^(agy|antigravity)$' {
        if ($Decision -eq "deny") {
            [Console]::Out.WriteLine("{`"decision`":`"deny`",`"reason`":`"$EscReason`"}")
        } elseif ($Decision -eq "ask") {
            [Console]::Out.WriteLine("{`"decision`":`"force_ask`",`"reason`":`"$EscReason`"}")
        } else {
            [Console]::Out.WriteLine('{"decision":"allow"}')
        }
    }
    '^cursor$' {
        if ($Decision -eq "deny") {
            [Console]::Out.WriteLine("{`"permission`":`"deny`",`"user_message`":`"$EscReason`"}")
        } elseif ($Decision -eq "ask") {
            [Console]::Out.WriteLine("{`"permission`":`"ask`",`"user_message`":`"$EscReason`"}")
        } else {
            [Console]::Out.WriteLine('{"permission":"allow"}')
        }
    }
    default {
        if ($Decision -eq "deny") {
            [Console]::Out.WriteLine("{`"hookSpecificOutput`":{`"hookEventName`":`"PreToolUse`",`"permissionDecision`":`"deny`",`"permissionDecisionReason`":`"$EscReason`"}}")
        } elseif ($Decision -eq "ask") {
            [Console]::Out.WriteLine("{`"hookSpecificOutput`":{`"hookEventName`":`"PreToolUse`",`"permissionDecision`":`"ask`",`"permissionDecisionReason`":`"$EscReason`"}}")
        } else {
            [Console]::Out.WriteLine('{}')
        }
    }
}
