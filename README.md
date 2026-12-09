# The Rust Room (TSaR)

TSaR is a coding team that runs on your own Windows PC. It seats AI coding assistants (Claude, Codex or both) around one table, gives you a window to watch and direct them, and keeps every project in its own room. The rooms and their files live on your PC; only the assistant you chose processes its own requests.

Setup installs everything and opens a TSaR room for you, ready to use. After you clone, you do not need a terminal, an administrator prompt or any scripts.

**New here?** Read [what it is and how to start](SUMMARY_AND_START_HERE.md).

## Earlier beta overview

[Watch the TSaR project overview on YouTube](https://www.youtube.com/watch?v=PcVFgWb3TRY). The video shows an earlier beta. Follow the [current install steps](#set-it-up) for this release.

## What you need

· Windows 11, 64-bit (Windows 10 version 1809 or later may work but isn't tested), and a normal (non-administrator) Windows account.
· A Claude or a Codex subscription (or both) to sign in with.
· Git, to clone this repository and later to `git pull` updates. If Git is missing when Setup runs, Setup fetches a private copy for TSaR to use.
· An internet connection for the first setup.
· A Windows profile folder whose name uses plain English letters, digits and punctuation. Spaces are fine.

## Set it up

1. Clone this repository: `git clone https://github.com/jakebotticello/TheSituationRoom.git`
2. Open the folder and double-click `Setup.exe`.
3. Choose **Claude**, **Codex** or **Both**, then click through. Setup installs what your PC is missing and checks every download against a published digest.
4. TSaR opens when Setup finishes. If you need to sign in, your browser opens your Claude or Codex sign-in by itself: finish it there. If you are already signed in, TSaR goes straight on.

Then a project room named **TSaR** starts on your clone and one assistant begins work there. There is no project to create and no Start button to find. With **Both**, the room starts when Claude is connected and Codex connects whenever you are; the setup card keeps a Connect button for it, and for retrying a sign-in.

Ask the assistant to explain the window, or to answer a question about the code in your clone. It can read it.

## Update

1. Open a terminal in your clone and run `git pull`.
2. Double-click `Setup.exe` again. It tells you when TSaR is already up to date, and otherwise installs the new version beside the old one.

To add the other assistant later, run `Setup.exe` again and choose **Both**. Taking one away is not supported; Setup refuses it.

## If Setup stops

Setup names the step that failed. The PC may be partly set up: a download that was rejected is never used, but steps that had already finished stay finished. Fix the cause, then run `Setup.exe` again. It rechecks what is installed, continues or repairs it, downloads only what is still missing, and keeps your projects and data. It does not roll anything back.

**Before anything is changed**

| What it says | What to do |
|---|---|
| The profile folder name has a character outside plain ASCII | Use a Windows account whose profile folder uses plain English characters. |
| Setup.exe must stay in the root of the clone | Run the `Setup.exe` that sits in the top folder of the clone, not a copy. |
| This folder is not a git clone | Get the repository with `git clone`, not Download ZIP. |
| Another Python 3.13 is already installed for this account | Keep it. TSaR will not touch it, and this preview of Setup cannot install beside it. Open an issue saying it was the Python 3.13 message, or use another Windows account for now. |

**While it installs**

| What it says | What to do |
|---|---|
| A download failed | Check your internet connection and run Setup again. |
| The download is not the pinned file | Run `git pull` in the clone, then Setup. |
| Git could not read this folder as a clone, or could not name its HEAD commit | The clone is incomplete. Run `git pull` (or clone again), then run Setup. |
| A step "failed (exit N)", or something "is missing after its step" | Run Setup again. If it repeats, open an issue with the step name. |
| The Code Map runtime could not be downloaded | Check your connection and run Setup again. |

**When TSaR is installed but its setup step stopped** (the reason is in `%LOCALAPPDATA%\TSaR\preview\state.json`)

| What it says | What to do |
|---|---|
| Port 8780 or 8781 is held and TSaR is not installed here | Close the program using that port, then run Setup again. |
| The installed version is not an earlier version of this clone | Setup does not replace it. Run `git pull` in the clone; if it repeats, open an issue. |
| ... narrows or swaps the selection | You chose a different assistant than the one already set up. Choose the same, or **Both**. |
| This machine was seeded for something else | This PC was set up from a different folder or as a different install. Open an issue with the message. |
| The machine is partly seeded, a file will not read, the installed version is unusable, or the room was not registered | Do not delete anything. Open an issue with the message. |
| The switchboard did not come up within 60 seconds | Run Setup again. |
| Restarting room … failed | Open TSaR and start the TSaR room there. |
| A Codex pin or command-line step did not finish | Run Setup again. If it repeats, open an issue. |
| Sign-in was not completed in time | TSaR is installed. Open it and use **Connect** on the setup card, or run Setup again for a fresh sign-in. |

**In the TSaR window**

| What it says | What to do |
|---|---|
| Claude or Codex is not installed yet | Click **Install and connect**. |
| Claude or Codex needs you to sign in | Click **Connect** and finish the sign-in in your browser. |
| Waiting for you to finish signing in | Finish it in the browser, or click **Try the sign-in again**. |
| The assistant is installed, but not the version TSaR was tested with | Run Setup again to repair it. |
| Your TSaR room did not start | Click **Try starting again**. |

## Uninstall

Open Windows Settings, then Apps, and remove **TSaR**. It stops TSaR's scheduled tasks and running programs first, and refuses if it cannot. Uninstall removes only what Setup put in TSaR's own program folder, including any Python or Git that Setup installed for it. Your clone, your projects, TSaR's data and your Claude and Codex sign-ins stay.

## Contributing

Pull requests are welcome. We do not merge on GitHub. A pull request is fetched and reviewed locally. If it is accepted, we bring the change into TSaR's own source and it ships in the next release here, and we close the pull request with a link to that release. If it is not, we say why.

Open an issue for anything Setup says that is not covered above. Give the step name, any exit code, and the error line with your user name and folder paths removed. Do not post `state.json` or whole logs: they can hold paths and output from your PC.
