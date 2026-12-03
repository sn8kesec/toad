# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

## 0.6.20+fork.1

This is the first preview build of the sn8kesec Toad fork. The proposed
GitHub prerelease tag is `v0.6.20-fork.1`. Python treats `0.6.20+fork.1` as a
local build of `0.6.20`. Run `toad --version` to see the installed version.

The approval prompt keeps your draft in focus. The transcript keeps your place
when you scroll up. Use Ctrl+O for the agent's options and Ctrl+T to review
changes. The review shows edits reported by the agent this turn and changes against
the last commit across the repository.

### Install or return to upstream

From the root of a checkout of the fork, install it with Python 3.14.

```sh
uv tool install --force --reinstall --python 3.14 .
toad --version
```

Once the tag is available on GitHub, you can install the preview without a
checkout.

```sh
uv tool install --force --python 3.14 'batrachian-toad @ git+https://github.com/sn8kesec/toad.git@v0.6.20-fork.1'
```

To return to upstream Toad, reinstall version 0.6.20 from PyPI. The final command should print `0.6.20`.

```sh
uv --no-config tool install --force --reinstall --python 3.14 --index https://pypi.org/simple 'batrachian-toad===0.6.20'
toad --version
```

### Known limits

- Toad sends one prompt at a time. If you press Enter during a turn, Toad
  keeps the draft. Submit it again when the turn ends.
- A lost agent connection ends the active turn. Session reopening depends on
  the agent's ACP support. This preview has no message queue or reconnect flow.
- The turn review uses diffs reported by completed ACP tool calls. Edits made
  from a shell command can be absent from that view.
- The working-tree review compares the working copy to the last commit. When
  the working copy differs, the review shows it. If the working copy matches
  the last commit, the review can show a staged change and mark it as staged. The review lists up to 200 paths and omits text diffs for binary
  files or files that exceed the size limits.
- Read groups, the session and launcher redesigns, and image attachments
  are outside this preview.

### Changed

- Style tweak for compact prompt
- Fix for overly wide question text
- Show the running tool and the time of the turn in a line above the prompt; quotes remain a setting
- Name a session by the title from the agent, unless it was renamed
- Show the agent's model and effort, and change any option of the agent with ctrl+o
- The review of changes also lists the working tree of a git repository, against its last commit
- At the end of a turn with edits, a row says how many files changed; ctrl+t, a click or /toad:review shows the diffs
- A finished thought is one line, which a click or space expands
- Messages, thoughts, tool calls and notes have one left edge, and the rail is only beside the selected block
- Ctrl+C stops a foreground shell command that has printed nothing, if the shell setting is the name of a shell with job control, and arguments
- Edits are expanded by default, and show how many lines they add and remove; "Tool call expand" in settings has the earlier choices
- A running command shows its last three lines and its time, and a finished one how long it took and how many lines it printed
- Titles of tool calls are one line with paths relative to the project, and a call with no result shows – at the end of the turn
- A selection is copied with a flash, and not a notification
- The approval card for an edit shows the files again, and does not cover the prompt
- A completed tool call whose output is text is no longer shown as pending
- A project directory that is removed no longer types paths into the prompt
- Show how many new blocks there are below, for a reader who scrolled up
- Output does not move the block at the cursor, and leaving a terminal does not move a reader
- A late update does not bring back a tool call that was removed
- Agent thoughts have no scrollbar of their own
- Agent logs have timestamps, are limited in size and age, and leave out account details
- Record where the app was when it stops responding, in a `stalls` log
- Ask before an agent reads or writes a file outside the project with the ACP file methods

## [0.6.20] - 2016-05-22

### Added

- Added Grok to store

## [0.6.19] - 2026-05-22

### Added

- Added context usage and context to status line


## [0.6.18] - 2026-05-17

### Fixed

- Fixed issue that affected OpenCode

## [0.6.17] - 2026-05-14

### Fixed

- Fixed issue with broken code display

## [0.6.16] - 2026-04-19

### Changed

- Added textual-diff-view, which started life here

### Added

- Added diff settings for annotations and wrapping

## [0.6.15] - 2026-04-05

### Changed

- Reduced resize lag

## [0.6.14] - 2026-03-30

### Fixed

- Fixed Claude Code ACP command

## [0.6.13] - 2026-03-30

### Fixed

- Fixed issues with auto-completing root paths

### Changed

- Updated claude acp adapter installer

## [0.6.12] - 2026-03-13

### Fixed

- Fix broken output with Typeguard dependency

## [0.6.11] - 2026-03-13

### Added

- Added prompt message to settings

## [0.6.10] - 2026-03-13

### Fixed

- Fixed for agent that send blank text update (Mistral)

## [0.6.9] - 2026-03-11

### Fixed

- Fixed tool calls not refreshing
- Fixed tool call ordering
- Fixed anchoring behavor

### Changed

- Re-enabled experimental GC management via Textual
- The `end` key will now scroll the conversation to the end, if the cursor is already at the end of the prompt 

### Added

- Added Cursor to store

## [0.6.8] - 2026-03-03

### Fixed

- Removed gc management, due to expected memory issues

## [0.6.7] - 2026-03-02

### Fixed

- Fix for throbber crash

## [0.6.6] - 2026-03-02

### Changed

- Style tweaks for tools
- Some GC optimizations to smooth startup and scrolling

## [0.6.5] - 2026-02-27

### Added

- Added experimental OpenClaw support

## [0.6.4] - 2026-02-26

### Fixed

- Fixed large plans not appearing

### Changed

- Additional style tweaks, restore success color for terminal tools, tweaked margins for blocks

## [0.6.3]- 2026-02-25

### Changed

- Updated and improved style for Plans and Terminal tools

## [0.6.2]- 2026-02-24

### Changed

- Reverted a dubious style change on the store page

## [0.6.1] - 2026-02-24

### Changed

- New index for fuzzy searching makes searches faster for large repos

## [0.6.0] - 2026-02-16

### Added

- Added project directory switcher
- Added sessions, sessions tabs, sessions screen

### Fixed

- Fixed handling of agents that post null responses (OpenCode)

### Changed

- Added semantic styled edge to diff view

## [0.5.38] - 2026-02-01

### Fixed

- Fixed issue with agents empty thoughts breaking the block cursor

### Changed

- PathSearch and SlashCommand inputs are now overlays to avoid moving conversation content

## [0.5.37] - 2026-02-01

### Fixed

- Fixed session resume

## [0.5.36] - 2026-01-30

### Added

- Added toad.db sqlite database for non-config data
- Added Resume dialog (currently experimental, as agents don't yet support ACP)
- Added setting to disable title blink

### Fixed

- Fixed issue with empty terminal tools

## [0.5.35] - 2026-01-21

### Added

- Added GitHub CoPilot

### Changed

- The launcher hotkeys will now launch the agent immediately, and not just highlight the agent

## [0.5.34] - 2026-01-16

### Added

- Added display of slash command hints
- Added /toad:clear slash command

## [0.5.33] - 2026-01-16

### Fixed

- Fixed character level diff highlights

## [0.5.32] - 2026-01-15

### Fixed

- Fixed broken text form the input in commands

## [0.5.31] - 2026-01-14

### Changed

- Fix for diff highlights
- Minor cosmetic things

## [0.5.30] - 2026-01-14

### Fixed

- Fixed Terminals not focusing on click
- Fixed tool calls not rendered
- Fixed Kimi run command
- Fixed permissions screen not dispaying if "kind" is not set

### Added

- Added reporting of errors from acp initialize call
- Added Interrupt menu option to terminals

## [0.5.29] - 2026-01-11

### Added

- Set process title
- Additional help content

## [0.5.28] - 2026-01-11

### Fixed

- Fixed crash when running commands that clash with Content markup

## [0.5.27] - 2026-01-10

### Changed

- Updated Hugging Face Inference providers

## [0.5.26] - 2026-01-10

### Fixed

- Fixed issue with missing refreshes

### Added

- Added Target lines, and Additional lines, to settings

## [0.5.25] - 2026-01-09

### Added

- Added F1 key to toggle help panel
- Added context help to main widgets

### Changed

- Changed sidebar binding to ctrl+b

## [0.5.24] - 2026-01-08

### Added

- Added sound for permission request
- Added terminal title
- Added blinking of terminal title when asking permission
- Added an error message if the agent reports an internal error during its turn

## [0.5.23] - 2026-01-06

### Fixed

- A few style issue: tree background, status line padding

## [0.5.22] - 2026-01-06

### Fixed

- Fixes for settings combinations not taking effect

### Changed

- Restored prompt history
- The `/about` slash command has been renamed to `/toad:about`, to crate a namespace for future Toad commands

## [0.5.21] - 2026-01-05

### Changed

- Settings screen will now expand to full width when the screen is < 100 characters
- Sidebar will float if focused and "hide sidebar when not in use" setting is True
- Replace mac and linux shell settings with a single setting (you may have to update this you have changed the default)

### Fixed

- A more more defensive approach to watching directories, which may fixed stalling problem

## [0.5.20] - 2026-01-04

### Changed

- Smarter filesystem monitoring to avoid refreshes where nothing has changed

## [0.5.19] - 2026-01-04

### Added

- Added surfacing of "stop reason" from agents.
- Added `TOAD_LOG` env var (takes a path) to direct logs to a path.

## [0.5.18] - 2026-01-03

### Fixed

- Fixed footer setting

## [0.5.17] - 2026-01-03

### Fixed

- Fixed prompt settings not taking effect
- Fixed tool calls expanding but not updating the cursor

### Added

- Added atom-one-dark and atom-one-light themes

### Changed

- Allowed shell commands to be submitted prior to agent ready

## [0.5.15] - 2026-01-01

### Added

- Added pruning of very long conversations. This may be exposed in settings in the future.

### Fixed

- Fixed broken prompt with in question mode and the app blurs
- Fixed performance issue caused by timer

## [0.5.14] - 2025-12-31

### Added

- Added optional os notifications
- Added dialog to edit install commands

### Changed

- Copy to clipboard will now use system APIs if available, in addition to OSC52
- Implemented alternate approach to running the shell

## [0.5.13] - 2025-12-29

### Changed

- Simplified diff visuals
- Fixed keys in permissions screen

### Fixed

- Fixed broken shell after running terminals

## [0.5.12] - 2025-12-28

### Fixed

- Fixed eroneous suggestion on buffered input 

## [0.5.11] - 2025-12-28

### Fixed

- Fixed tree picker when project path isn't cwd

## [0.5.10] - 2025-12-28

### Added

- Added a tree view to file picker

## [0.5.9] - 2025-12-27

### Changed

- Optimized directory scanning and filtering. Seems fast enough on sane sized repos. More work require for very large repos.
- Fixed empty tool calls with terminals

## [0.5.8] - 2025-12-26

### Fixed

- Fixed broken tool calls

## [0.5.7] - 2025-12-26

### Changes

- Cursor keys can navigate between sections in the store screen
- Optimized path search
- Disabled path search in shell mode
- Typing in the conversation view will auto-focus the prompt

### Added

- Added single character switches https://github.com/batrachianai/toad/pull/135

## [0.5.6] - 2025-12-24

### Fixed

- Fixed agent selector not focusing on run.
- Added project directory as second argument to `toad acp` rather than a switch.

## [0.5.5] - 2025-12-22

### Fixed

- Fixed column setting not taking effect

## [0.5.0] - 2025-12-18

### Added

- First release. This document will be updated for subsequent releases.


[0.6.20]: https://github.com/batrachianai/toad/compare/v0.6.18...v0.6.20
[0.6.18]: https://github.com/batrachianai/toad/compare/v0.6.17...v0.6.18
[0.6.17]: https://github.com/batrachianai/toad/compare/v0.6.16...v0.6.17
[0.6.16]: https://github.com/batrachianai/toad/compare/v0.6.15...v0.6.16
[0.6.15]: https://github.com/batrachianai/toad/compare/v0.6.14...v0.6.15
[0.6.14]: https://github.com/batrachianai/toad/compare/v0.6.13...v0.6.14
[0.6.13]: https://github.com/batrachianai/toad/compare/v0.6.12...v0.6.13
[0.6.12]: https://github.com/batrachianai/toad/compare/v0.6.11...v0.6.12
[0.6.11]: https://github.com/batrachianai/toad/compare/v0.6.10...v0.6.11
[0.6.10]: https://github.com/batrachianai/toad/compare/v0.6.9...v0.6.10
[0.6.9]: https://github.com/batrachianai/toad/compare/v0.6.8...v0.6.9
[0.6.8]: https://github.com/batrachianai/toad/compare/v0.6.7...v0.6.8
[0.6.7]: https://github.com/batrachianai/toad/compare/v0.6.6...v0.6.7
[0.6.6]: https://github.com/batrachianai/toad/compare/v0.6.5...v0.6.6
[0.6.5]: https://github.com/batrachianai/toad/compare/v0.6.4...v0.6.5
[0.6.4]: https://github.com/batrachianai/toad/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/batrachianai/toad/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/batrachianai/toad/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/batrachianai/toad/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/batrachianai/toad/compare/v0.5.38...v0.6.0
[0.5.38]: https://github.com/batrachianai/toad/compare/v0.5.37...v0.5.38
[0.5.37]: https://github.com/batrachianai/toad/compare/v0.5.36...v0.5.37
[0.5.36]: https://github.com/batrachianai/toad/compare/v0.5.35...v0.5.36
[0.5.35]: https://github.com/batrachianai/toad/compare/v0.5.34...v0.5.35
[0.5.34]: https://github.com/batrachianai/toad/compare/v0.5.33...v0.5.34
[0.5.33]: https://github.com/batrachianai/toad/compare/v0.5.32...v0.5.33
[0.5.32]: https://github.com/batrachianai/toad/compare/v0.5.31...v0.5.32
[0.5.31]: https://github.com/batrachianai/toad/compare/v0.5.30...v0.5.31
[0.5.30]: https://github.com/batrachianai/toad/compare/v0.5.29...v0.5.30
[0.5.29]: https://github.com/batrachianai/toad/compare/v0.5.28...v0.5.29
[0.5.28]: https://github.com/batrachianai/toad/compare/v0.5.27...v0.5.28
[0.5.27]: https://github.com/batrachianai/toad/compare/v0.5.26...v0.5.27
[0.5.26]: https://github.com/batrachianai/toad/compare/v0.5.25...v0.5.26
[0.5.24]: https://github.com/batrachianai/toad/compare/v0.5.23...v0.5.24
[0.5.23]: https://github.com/batrachianai/toad/compare/v0.5.22...v0.5.23
[0.5.22]: https://github.com/batrachianai/toad/compare/v0.5.21...v0.5.22
[0.5.21]: https://github.com/batrachianai/toad/compare/v0.5.20...v0.5.21
[0.5.20]: https://github.com/batrachianai/toad/compare/v0.5.19...v0.5.20
[0.5.19]: https://github.com/batrachianai/toad/compare/v0.5.18...v0.5.19
[0.5.18]: https://github.com/batrachianai/toad/compare/v0.5.17...v0.5.18
[0.5.17]: https://github.com/batrachianai/toad/compare/v0.5.16...v0.5.17
[0.5.16]: https://github.com/batrachianai/toad/compare/v0.5.15...v0.5.16
[0.5.15]: https://github.com/batrachianai/toad/compare/v0.5.14...v0.5.15
[0.5.14]: https://github.com/batrachianai/toad/compare/v0.5.13...v0.5.14
[0.5.13]: https://github.com/batrachianai/toad/compare/v0.5.12...v0.5.13
[0.5.12]: https://github.com/batrachianai/toad/compare/v0.5.11...v0.5.12
[0.5.11]: https://github.com/batrachianai/toad/compare/v0.5.10...v0.5.11
[0.5.10]: https://github.com/batrachianai/toad/compare/v0.5.9...v0.5.10
[0.5.9]: https://github.com/batrachianai/toad/compare/v0.5.8...v0.5.9
[0.5.8]: https://github.com/batrachianai/toad/compare/v0.5.7...v0.5.8
[0.5.7]: https://github.com/batrachianai/toad/compare/v0.5.6...v0.5.7
[0.5.6]: https://github.com/batrachianai/toad/compare/v0.5.5...v0.5.6
[0.5.5]: https://github.com/batrachianai/toad/compare/v0.5.0...v0.5.5
[0.5.0]: https://github.com/batrachianai/toad/releases/tag/v0.5.0
