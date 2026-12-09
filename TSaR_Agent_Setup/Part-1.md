# Setting up TSaR, Part 1 of 2: §1–8 (what it is, the five questions, the installers, the clone)

Read `../TSaR_Agent_Setup.md` first: its rules for you, the agent, hold in every step here. Part 2 (`Part-2.md`, §9–16) continues in the SAME PowerShell window. Keep the person's answers to Q1–Q5 and the variables you set here, because Part 2 uses them.

## 1. What TSaR is, in plain words

TSaR (The Rust Room) runs on your PC. It starts a small team of AI coding seats (Claude Code, and Codex if you have it) and gives you one cockpit, in its own window, to watch and steer them. Everything it serves is on loopback ports of your own machine. Setup reaches the network only to download installers (Python, Git, Node, GitHub CLI), `pip` packages, and for the Claude Code and Codex sign-ins and traffic those tools make themselves.

Two review modes, decided by what is configured, not what is installed. The one switch is whether the machine config pins a Codex build (step 10). Nothing else enters it: not whether Codex is signed in, and not whether a Codex seat has ever started.
· FULL: a Codex build is pinned. The review seat (REV) runs on the other vendor from the lead seat (OC) it checks. For that seat to actually work, Codex must also be signed in (step 7). That is a setup step of its own, and FULL mode doesn't check it.
· LIMITED: no Codex build is pinned. The review seat runs on Claude too, on a different underlying model from the lead seat's: with the lead seat on Opus, the review seat gets Sonnet. Two ids of one model (for example the 1M-context variant) count as the same model. A review seat added later follows the same rule.
In LIMITED mode the room refuses a review seat and a lead seat on the same underlying model, by name. A change that would make that pair is refused, even from the cockpit. A pair the room already holds at start stops the start. The cockpit shows a **Review: LIMITED** badge in LIMITED mode and shows nothing in FULL mode. The badge reads the pin as the room found it at start. It is not proof that any seat started. LIMITED is a real mode, not a failure.

## 2. Tell the person what is coming, then ask five questions (before any command but Q4's `tzutil /g`)

Say this first: setup takes 30 to 60 minutes; the installers (Python, Node) can look frozen for 5 to 10 minutes on a fresh PC and are not; do not close the window; turn QuickEdit off in the console you use (Properties, Options, untick QuickEdit Mode) because a stray click inside the window pauses the process. Where the console has no such setting, skip it.

Q1. Do you have a Codex account, and will you sign in to it during setup? The program need not be installed yet: step 7 installs it. Only a clear yes takes step 7 and FULL mode. Anything else: confirm LIMITED with the person, then skip step 7 and the Codex pin in step 10. Every review seat is then Claude on a different model from the lead seat (step 1).
Q2. Where is the TSaR folder you were given? It can be anywhere; step 5 copies it to `C:\TSaR`. Keep that destination exactly: the project folder's path must have only letters, digits, dots, hyphens and underscores, because a space or bracket makes the permission rules refuse by name. The limit is on `C:\TSaR` only; the canon folder in Q3 may have spaces.
Q3. Do you have your own universal canon: a folder of short `.md` files every seat reads at boot, the first being your rules file? Which folder, which files, in boot order? None yet: you help write them, step 9.
Q4. Your time zone. Run `tzutil /g`, map that Windows name to its IANA name (for example `Pacific Standard Time` is `America/Los_Angeles`), and confirm the IANA name with the person. A machine left without one reads UTC and its timestamps are wrong for them.
Q5. Do you want rooms that create their own GitHub repositories? Your first room (step 14) needs no GitHub at all: it skips the remote and push steps by design. Only a GitHub-backed Create needs `gh`. Yes: `gh` goes in now (step 8), because installing it before the first start is the normal order. No: skip step 8; it can be added later.

## 3. Install Python

```
$v = '3.13.14'
$v
Invoke-WebRequest "https://www.python.org/ftp/python/$v/python-$v-amd64.exe" -OutFile "$env:TEMP\py.exe"
Start-Process "$env:TEMP\py.exe" -ArgumentList '/passive', 'InstallAllUsers=0', 'PrependPath=1', 'Include_test=0', '/log', "$env:TEMP\py.log" -Wait
```
`/passive` shows a progress window; `-Wait` returns when the installer exits. Wait for the exit: the installer writes PATH and installs pip AFTER its window looks idle, and stopping it early skips both. It is hung only if the `msiexec` CPU has not moved for 10 minutes (read `$env:TEMP\py.log` first).

Then run the PATH line (the same one after EVERY installer in this guide, and in any new window), then `python --version` and `python -m pip --version`:
```
$env:Path = [Environment]::GetEnvironmentVariable('Path','User') + ';' + [Environment]::GetEnvironmentVariable('Path','Machine') + ";$env:USERPROFILE\.local\bin;$env:APPDATA\npm"
python --version
python -m pip --version
```
Both must print a version.
Touches: Python's own per-user install (`InstallAllUsers=0`) and the person's user PATH (`PrependPath=1`); no TSaR file. The `py` launcher is a separate part with its own defaults (`Include_launcher=1`, `InstallLauncherAllUsers=1`): it may install for all users, and Windows may ask the person to approve that. The PATH line changes this window only. Python's installer options: https://docs.python.org/3.13/using/windows.html#installing-without-ui

## 4. Install Git for Windows

```
$a = (Invoke-RestMethod https://api.github.com/repos/git-for-windows/git/releases/latest).assets | Where-Object { $_.name -like 'Git-*-64-bit.exe' } | Select-Object -First 1
$a.name
Invoke-WebRequest $a.browser_download_url -OutFile "$env:TEMP\git.exe"
Start-Process "$env:TEMP\git.exe" -ArgumentList '/VERYSILENT', '/NORESTART' -Wait
```
Run the PATH line from step 3, then `git --version`; it must print a version.
Touches: the Git for Windows install, in the folder and PATH entries its installer chooses; no TSaR file. Git's silent-install options: https://gitforwindows.org/silent-or-unattended-installation.html

## 5. Get TSaR into `C:\TSaR` as a git repository with a `main` branch

The installer archives from `main`, so the folder must be a repository with at least one commit. Set `$src` to the folder from Q2 and print it:
```
$src = 'C:\Users\Public\TSaR'
$src
Test-Path C:\TSaR
```
(The `$src` line above is an example value; set it to the person's real folder.) Three cases:
· `Test-Path` prints `False`: copy, with the one line `Copy-Item -Recurse $src C:\TSaR`.
· It prints `True` and `$src` is that same folder (compare the two full paths; `(Resolve-Path $src).Path` prints one): copy nothing.
· It prints `True` and `$src` is a different folder, empty or not: STOP and ask the person. Never copy into an existing folder, which nests the tree or mixes two trees.
Then, in the first two cases, always run this check:
```
git -C C:\TSaR rev-parse --is-inside-work-tree
git -C C:\TSaR branch --show-current
git -C C:\TSaR log -1
```
Read the three answers and pick exactly one case:
· The three print `true`, `main` and a commit: the folder is already a clone. Skip the block below and go to "Start the cockpit's setup" at the end of this step.
· The first prints `fatal: not a git repository` (an unzipped copy with no repository): run the block below.
· Anything else (a repository on another branch, one with no commit, any other error): STOP. Show the person the three answers and ask. Never run `init`, `add` or `commit` on a folder that is already a repository.
The block, one command at a time, only for the unversioned copy. The name and email are set on this folder's repository only; the person's own git config is not touched.
```
git -C C:\TSaR init -b main
git -C C:\TSaR config user.name TSaR
git -C C:\TSaR config user.email tsar@example.invalid
git -C C:\TSaR add -A
git -C C:\TSaR commit -q -m "TSaR first commit"
git -C C:\TSaR rev-parse HEAD
git -C C:\TSaR status --porcelain
```
The last command must print nothing. Touches: `C:\TSaR` only, its files and its own `.git\config` (`user.name`, `user.email`); the person's global git config is not touched. This guide assumes the person already has the TSaR folder; how it is first distributed is outside it.

**Start the cockpit's setup, in the background.** Step 13's window needs its own Python environment, which takes a few minutes to build. Start it now, once, in both cases above, so it runs while the person signs in (steps 6 and 7):
```
$frame = Start-Process C:\TSaR\frame\setup.cmd -WindowStyle Hidden -PassThru -RedirectStandardOutput "$env:TEMP\frame-setup.log" -RedirectStandardError "$env:TEMP\frame-setup.err"
$null = $frame.Handle
```
Nothing is checked here: step 13 waits for it and reads its result, so go on to step 6. The second line keeps the exit code readable; keep `$frame`. Until step 13, run neither `setup.cmd` nor `run.cmd`.
Touches: `C:\TSaR\frame\.venv\` (git ignores it, so the `git status` checks in this guide are unaffected), pip's own cache, and the two log files in `%TEMP%`.

## 6. Claude Code, then the person signs in

```
irm https://claude.ai/install.ps1 | iex
```
Run the PATH line (it carries `%USERPROFILE%\.local\bin`: this installer does not add it to PATH), then:
```
claude --version
claude mcp list
claude
```
`claude mcp list` must show no `tsar` entry yet. You start `claude` in this window; it opens its sign-in. Hand it over to the PERSON: they sign in in their own browser (you never see the code or the account), type `/exit` in this window, and tell you it's done. Wait for their word; nothing you run checks the sign-in.
Touches: `%USERPROFILE%\.local\bin\claude.exe`, its version files under `%USERPROFILE%\.local\share\claude`, and Claude Code's own sign-in, which you never open. Claude Code's native install and removal: https://code.claude.com/docs/en/setup (removal: https://code.claude.com/docs/en/setup#uninstall-a-native-installation).
TSaR's own processes (the room, and `room.vendor_mcp` in step 12) find `claude` through their own PATH, then the user and machine PATH as Windows holds them now, then `%USERPROFILE%\.local\bin`, so a scheduled task made before this install still finds it. Your PowerShell window still needs the PATH line.

## 7. Codex (only if Q1 was yes)

Stock Windows refuses to run npm's `.ps1` shims ("running scripts is disabled on this system"). `RemoteSigned` for the current user lets local scripts run and still blocks unsigned downloaded ones, and it persists into the person's later windows (a per-window setting would not). Set it, install Node LTS, then Codex:
```
$prior = Get-ExecutionPolicy -Scope CurrentUser
$prior
Set-ExecutionPolicy RemoteSigned -Scope CurrentUser -Force
$n = ((Invoke-RestMethod https://nodejs.org/dist/index.json) | Where-Object { $_.lts } | Select-Object -First 1).version
$n
Invoke-WebRequest "https://nodejs.org/dist/$n/node-$n-x64.msi" -OutFile "$env:TEMP\node.msi"
Start-Process msiexec -ArgumentList '/i', "$env:TEMP\node.msi", '/passive', '/norestart', '/log', "$env:TEMP\node.log" -Wait
```
The Node window sits on "Preparing to install..." with a busy cursor for 2 to 3 minutes before the bar moves: tell the person it is not hung. Run the PATH line, then:
```
node --version
npm install -g @openai/codex
codex --version
codex login
```
`codex login` opens the sign-in: the person signs in in their own browser and tells you it's done. Wait for their word.
Touches: the CurrentUser execution policy (Windows registry), the Node install and its PATH entry, npm's global folder `%APPDATA%\npm`, and Codex's own sign-in, which you never open. Codex manages where that sign-in is kept: the Windows credential store, or in file mode a file under `$env:CODEX_HOME` when set, else `%USERPROFILE%\.codex`. Sources: the execution policy at https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.security/set-executionpolicy?view=powershell-5.1 ; the MSI options at https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/msiexec ; the Codex CLI at https://learn.chatgpt.com/docs/codex/cli.md ; Codex sign-in and credential storage at https://learn.chatgpt.com/docs/auth.md

Tell the person the `RemoteSigned` setting stays on their account after this setup, and tell them the value `$prior` printed before you changed it; to put it back later, they run `Set-ExecutionPolicy` with that exact value and `-Scope CurrentUser`. Check it took: `Get-ExecutionPolicy -List` must show `RemoteSigned` on the `CurrentUser` line. Then the one check that needs another window: open a NEW PowerShell window, run the PATH line and `codex --version` there (it must print a version), close that window and go back to the original one, where your variables still are.

## 8. GitHub CLI (only if Q5 was yes)

Some PCs have no `winget` (the Windows Sandbox has none), so use the MSI. Open the GitHub CLI releases page (`https://github.com/cli/cli/releases/latest`), take the asset ending `windows_amd64.msi`, save it as `$env:TEMP\gh.msi`, and install it. Set `$msi` to the saved file's full path and print it first:
```
$msi = "$env:TEMP\gh.msi"
$msi
Start-Process msiexec -ArgumentList '/i', $msi, '/qn' -Wait
```
Run the PATH line, then `gh --version`. `gh` sign-in is interactive and the person's own to do: after the MSI, you start `gh auth login` in this window and hand it to them; they finish it in their own browser (you never see the code or the account) and tell you it's done. Wait for their word. Until they sign in, the cockpit's Check account button answers `gh_not_logged_in`, and `gh_missing` means this step did not take. Neither blocks the first room. Touches: the GitHub CLI install, its PATH entry and its own sign-in store; no TSaR file. Sources: the gh Windows install at https://github.com/cli/cli/blob/trunk/docs/install_windows.md ; gh sign-in at https://cli.github.com/manual/gh_auth_login ; the MSI options at https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/msiexec

