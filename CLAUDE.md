# Working rules for Panopticon

Panopticon records hardware-triggered video from any number of machine-vision
cameras on Windows. Basler cameras run through pypylon and FLIR cameras through
the Spinnaker C API. It encodes on an NVIDIA GPU while it captures, and writes
trigger-aligned videos, ChArUco calibrations and optogenetic stimulation
records. The GUI is PyQt5. `gui_app/` is shared with the 3dface rig: each rig
differs only in its profile (`profiles/*.yaml`), and `profiles/3dface.yaml` must
keep loading and behaving.

This file states the rules the code relies on, in the present tense. The
reasons behind the numbers, and what was tried, are in
[docs/HISTORY.md](docs/HISTORY.md). Live measurements are in
[docs/INTERNALS.md](docs/INTERNALS.md). A number marked "reference rig" comes
from the nine-camera 3dpose rig (its profile, its `.pfs`, its cameras'
firmware or a measurement on it), never from code.

Launch with `uv run gui.py`. `gui.py --profile NAME` opens that profile and
remembers it. `gui.py --force` starts a second instance, for an operator who has
checked by hand that no other one holds the hardware.

## Conventions

- The offline suites (`test_*.py`), the dev probes (`probe_lag.py`,
  `probe_seq.py`, `probe_abuse.py`, `probe_cpu_load.py`, `probe_mp.py`) and
  `tools/` are local-only by the maintainer's choice. They are gitignored and
  are not in the public tree, so public docs never tell a reader to run them.
  In a working tree that has them, run the matching suite after touching a
  module (plain scripts, no pytest, with `QT_QPA_PLATFORM=offscreen`):
  - `test_stim_compiler.py` and `test_stim_trace.py` after `stim_compiler.py`
    or `stim_trace.py`, and `test_collect.py` after `collect.py`;
  - `test_sketch_host.py` after `stim_compiler.py` or `stim_trace.py` too. It
    builds generated sketches for this computer and compares the pin with
    the trace. It skips without a host C++ compiler, so run it with
    `uv run --with ziglang`;
  - `test_stim_guard.py` and `test_widgets.py` after
    `widgets/stimulation_window.py`, `widgets/sidebar.py` or
    `widgets/stim_progress.py`;
  - `test_serial_handshake.py` after `serial_controller.py`;
  - `test_closed_loop.py` after `closed_loop.py` or `tracker_worker.py`, and
    `test_closed_loop_gui.py` after the window's closed-loop paths,
    `widgets/zone_editor.py` or the editor's zone code;
  - `test_frame_sync.py` after `frame_sync.py`;
  - `test_grab_failure.py` and `test_capture_faults.py` after `grab_thread.py`;
  - `test_sync_router_offline.py` after `sync_encode.py` (`test_sync_router.py`
    is its GPU half);
  - `test_ring_release.py` after anything that holds the NV12 ring
    (`grab_thread.py`, `sync_encode.py`, `camera_manager.py`, `gui_app/mp/`);
  - `test_board_coverage.py` after `board_detector.py`;
  - `test_focus.py` after `focus_worker.py`, `widgets/focus_window.py` or
    `charuco.py`;
  - `test_calibrate.py` and `test_calibrate_degenerate.py` after
    `1_calibrate.py`, and `test_solve_watch.py` after `solve_watch.py`;
  - `test_backend_contract.py` after `backends/__init__.py` or any backend,
    `test_spinc.py` after `_spinc.py` or `fake_spinc.py`, and
    `test_flir_backend.py` after `flir.py`;
  - `test_nvgil.py` after `nvenc.py` or `cuda_driver.py`, `test_retime.py`
    after `retime.py`, and `test_full_range.py` after `ffmpeg_cmd.py`;
  - `test_trigger_source.py` after `trigger_source.py`;
  - `test_logging.py` and `test_session_log_gui.py` after `logging_setup.py`;
  - `test_main_window_start.py`, `test_first_launch.py` and `test_flir_gui.py`
    after `main_window.py`, and `test_single_instance.py` after `gui.py`;
  - `test_probe_lag_sim.py` after `probe_lag.py`, `test_probe_flir.py` after
    `probe_flir.py`, and `test_probe_network.py` after `probe_network.py`;
  - `test_flir_doc.py` after `docs/FLIR.md` or anything it quotes;
  - `test_history_claude.py` after this file or `docs/HISTORY.md`;
  - `test_config_doc.py` after `docs/CONFIGURATION.md` or a profile template;
  - `test_readme_doc.py` after `README.md`, `CONTRIBUTING.md` or
    `docs/GLOSSARY.md`;
  - `test_troubleshooting_doc.py` after `docs/TROUBLESHOOTING.md` or
    `docs/INSTALLATION.md`;
  - `test_workflow_overview_doc.py` after `docs/WORKFLOW.md` or
    `docs/OVERVIEW.md`;
  - `test_internals_doc.py` after `docs/INTERNALS.md`, `docs/SIMULATION.md` or
    `docs/CPU_ENCODE.md`;
  - `tools/doc_style_check.py` after any tracked page;
  - the doc suites also after a change to a constant or a message that a page
    quotes. They read `main_window.py`, `session_config.py`,
    `trigger_source.py`, `sync_encode.py`, `hardware_check.py`,
    `grab_thread.py`, `serial_controller.py` and `_launch.bat`, among others.
- In a working tree that has the local-only files,
  `bash tools/run_suite.sh <log_dir>` runs every hardware-free suite (all but
  `test_sync_router.py`) one at a time, each through `tools/run_nogpu.py`, so no
  suite takes an NVENC session. `test_sim_gui.py` reaches the GPU only with
  `PANOPTICON_TEST_GPU=1`. Never run the local-only `test_nvgil.py --gpu` and a
  GPU run of `test_sim_gui.py` at the same time.
- A test that validates a fix drives the real GUI the way an operator does, in
  the app launched with `gui.py` or a shortcut to it. Let the preview run,
  Record, stop, then Record again (and Calibrate) in the same process, and watch
  the process's memory between acquisitions. Headless probes, `CameraManager`
  scripts and scripts that build `MainWindow` themselves diagnose a fault but do
  not validate a fix. Some defects show only in the GUI: NV12 rings that outlive
  a recording pass every probe and suite, and then refuse the second Record for
  lack of RAM.
- `.gitignore` anchors `/_*.py` to the repository root. Keep the anchor. An
  unanchored `_*.py` also matches every `__init__.py` and
  `gui_app/backends/_spinc.py`, keeps them out of every commit and breaks a
  fresh clone. `!**/__init__.py` is a second guard. After adding a package or
  an underscore module, check `git ls-files "*__init__.py" "*_spinc.py"`.
- Camera vendor code lives in `gui_app/backends/`. `backends/__init__.py`
  defines the `CameraBackend` and `GrabResultProtocol` contracts,
  `KNOWN_BACKENDS` and `load_backend(name)`. `camera_manager` loads a backend
  with `load_backend(profile.camera_backend)`, hands the instance to each
  `GrabThread` and reads its optional members with `getattr`. Nothing outside
  `backends/` imports pypylon or loads Spinnaker, so a rig without an SDK fails
  in one place with a clear message. A new vendor is one new module, a name in
  `KNOWN_BACKENDS` and a branch in `load_backend()`.
- `gui_app/backends/_spinc.py` is the only code that loads the Spinnaker DLL,
  apart from PySpin itself, which only `gui_app/backends/pyspin_probe.py`
  imports, and only when `probe_flir.py --pyspin` runs. `_spinc` loads through
  `ctypes.CDLL`, never `PyDLL`, which holds the GIL through every wait, inside
  a scoped `os.add_dll_directory`. Never add the SDK's `bin64\vs2015` to
  `PATH`: its Qt5 DLLs would shadow PyQt5's. Importing `_spinc` or
  `fake_spinc` loads no DLL.
- `probe_flir.py` is tracked, because FLIR volunteers run it from the clone. It
  imports no vendor SDK: its optional `--pyspin` stage goes through
  `gui_app/backends/pyspin_probe.py`, and its other measurements call SpinC
  methods through `FlirBackend.api`, on cameras the backend would refuse.
  `test_flir_backend.py` fails if any other file imports PySpin. Its UNKNOWNS
  mirror `flir.py`'s docstring, and `test_probe_flir.py` fails when they drift.
- `docs/FLIR.md` quotes `probe_flir.py`'s stages and constants and the FLIR
  refusal texts, and `test_flir_doc.py` fails when they drift. Change the guide
  in the same commit as the code.
- No rig-specific numbers live in code. They live in the profile and reach the
  code through `session_config`. Do not repeat a profile value in a comment or
  a constant. Nothing assumes a camera count: it comes from the profile and the
  enumeration.
- Comments and docstrings state the rule and its reason in the present tense,
  with no dates, names, commit hashes or story (`CONTRIBUTING.md`). The story
  goes in `docs/HISTORY.md`.
- The window's state between launches lives in `gui_app/settings.py`, whose
  keys are spelled only there. It covers the window's geometry and the
  sidebar's width (0 when collapsed), and the session fields except the date.
  It also covers a hand-chosen output folder per profile, the Display sliders,
  the Stimulation editor's entry fields, the profiles added from a file and
  Flat final second per profile. Nothing that decides what reaches the trigger
  board is restored: the editor's canvas and the uploaded sketch stay per
  launch. A test that builds a sidebar, a window or the editor sets
  `PANOPTICON_SETTINGS_FILE` first.
- Blocking camera work (open, close, reconfigure) runs off the Qt main thread
  through `ui_workers.CallableWorker`. On the main thread the window would stop
  responding. Quitting mid-session abandons the incomplete data and deletes it
  (`_abandon_and_cleanup`).
- `rig_setup.apply_profile_to_manager` and `rig_setup.open_kwargs` are the path
  from a profile to a camera manager. The window, the local-only `probe_lag.py`
  (which `probe_mp.py` runs) and the capture workers go through them, and
  `apply_profile_to_manager` puts the profile's `log_level` in force.
  `probe_flir.py` and `probe_network.py` open cameras through the backend
  directly.

## Logging

- Printing never waits. `gui_app/logging_setup` replaces stdout and stderr.
  Each line gets a millisecond timestamp and its thread's name and goes on a
  bounded queue (`QUEUE_LINES`) that one writer thread drains to the log file.
  The console has a queue and a thread of its own, so a console window that is
  not being read holds up neither the file nor `session.log`. A full queue
  drops the line and counts it, and the writer reports "N log lines dropped".
- Add no flush, lock or file write to the print path. Never call
  `logging_setup.flush()`, `verbose()`, `debug()` or `transition()` from a grab
  or encoder thread. `flush()` finishes only the calling thread's unfinished
  line. In a capture worker the writer writes the worker's log file before it
  sends the line up the pipe to the parent, so a parent that stops reading
  cannot hold the worker's own log.
- The session header prints at every level. `log_level` takes normal, verbose or
  debug and defaults to verbose. Each level above normal adds cold-path detail
  only. `verbose` adds the requested and read-back camera settings, `[state]`
  transitions and the stop summary, and `debug` adds more, such as every `.pfs`
  feature the camera read back. Nothing logs per frame at any level, and the
  grab loop's stats line stays periodic.
- Regression runs compare the `[camN] exposure=` line verbatim, so read-backs go
  on lines of their own. Before comparing a log line with older output, strip
  the stamp `^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} \[[^\]]+\] `.
- Every recording and calibration folder gets `session.log`, the slice of the
  log from arm to finalize. Lines still queued at a native crash are lost, but
  `faulthandler` writes its traceback straight to the log file.

## Capture invariants

A break here usually gives an empty or misaligned recording that looks normal
until someone analyses it.

- Basler: never read `result.Array` in the grab loop. It copies the whole frame
  with the GIL held (0.84 ms per frame per camera at 1920 x 1200). Use
  `with result.GetArrayZeroCopy() as img:`. `np.frombuffer(GetBuffer())` copies
  too.
- `img` is a view over the driver buffer. It must not leave the `with` block or
  outlive `result.Release()`, and every consumer copies out of it. After the
  release the driver refills or frees that buffer, so a consumer that keeps
  `img` reads another frame's pixels or freed memory.
- `result.PaddingX` and `result.PaddingY` are checked on every frame, before the
  `with`. A nonzero value retires the camera, because row padding shears every
  frame. They are grab-result fields and always present. The `PaddingX` nodemap
  feature is a different thing, absent on the reference cameras. On FLIR,
  `retrieve()` checks the first image after each start (8 bits per pixel, a
  stride equal to the width, the opened size), and otherwise releases it and
  raises `FlirFrameError`.
- The NV12 ring is built with `np.full(..., 128, ...)`. That fills the chroma
  plane with its constant 128 and touches every page. `np.empty` or `np.zeros`
  puts a first-touch page fault (about 0.4 ms) back on the hot path.
- In kick mode a ring slot is written only while it is on the free list. The
  router owns a slot from `submit()` until the frame is encoded or dropped
  (`attach_ring`). A camera whose encoder falls behind finds no free slot and
  loses frames from its own video (`dropped_full`, no block ID). The pixels of a
  queued frame are never overwritten. That camera's video is then shorter than
  the others, and the session warnings name it.
- Every acquisition frees its NV12 rings when it stops. The grab thread drops
  its ring and free list when its loop ends, `_CameraSink.release_ring()` drops
  the router's references once that camera's encoder has exited, and
  `CameraManager.stop_acquisition` runs `gc.collect()` after every grab thread
  has exited. The ring, the router's sinks and the encoder threads refer to one
  another. Without the release the rings wait for a full garbage collection,
  which a quiet GUI may never run, and the next Record is refused for lack of
  RAM.
- The grab loop's critical path is retrieve, copy, queue, release, and nothing
  else. Encoders drain separately into `stream.h264` through PyNvVideoCodec
  (`gui_app/nvenc.py`) or libx264 (`gui_app/cpu_encode.py`). Encoding inline
  costs about 28% of frames (HISTORY.md).
- A camera that cannot start, realign or deliver is retired (`router.retire`): a
  failed StartGrabbing, a late arm (StartGrabbing returning after the barrier),
  grabs that all fail for `FAILED_GRAB_RETIRE_S`, or no frame since the triggers
  started. In kick mode the coordinator waits for every camera, so one camera
  that never publishes force-drops every trigger for all of them.
- `blockids.npy` records only frames that were persisted. A `queue.put_nowait`
  means the queue took the frame, not that it was encoded, and a dead encoder
  would map frame i to the wrong trigger. `sync_encode.stop()` reconciles each
  camera against its coded pictures plus the frames spilled raw
  (`coded + spilled`) and writes `WARNINGS.txt`. A release with no ring slot, or
  one still waiting at the stop deadline, is not recorded. No camera's `raw.bin`
  or block IDs are cut to another camera's length.
- Block ID equals trigger ordinal is an axiom, and one failure breaks it without
  a trace. A frame-ID block ID (every Basler camera, and a FLIR camera that uses
  its frame ID) counts frames the camera acquired, not triggers fired. A camera
  over its exposure ceiling ignores the next pulse and consumes no ID, so from
  then on its block ID N is trigger N+k, with no gap in `blockids.npy`. With
  `camera.flir.block_id_source: trigger_counter` the ID counts trigger edges,
  and an ignored trigger is a gap. The guard is
  `frame_sync.check_block_id_rate()`: the device clock is a hardware clock, so
  block IDs must advance at the trigger rate. It runs from
  `sync_encode.stop()`, from `align_recording()` before its `needs_alignment`
  early return, and from the main window's finalize in every non-kick mode.
  `BLOCK_RATE_TOL = 0.003` is measured. Do not widen it to 1% (HISTORY.md).
  Every camera off by the same amount means the reference (`frame_rate` or the
  timestamp unit) is wrong.
- Every backend normalises its counters to the contract: block ID 1 is the
  first frame after each StartGrabbing, and `TimeStamp` is a device clock in
  nanoseconds that keeps running across a stream restart. The Basler backend
  logs each camera's timestamp tick rate and warns when it is not 1 GHz.
- Cameras drop frames independently, so frame i is not the same trigger on every
  camera. Each frame's block ID goes to `blockids.npy`. Real-time kick-out
  (`realtime_kick: true`, the default) aligns the videos by trigger while
  recording: it encodes a trigger only once every camera caught it. Post-hoc
  alignment (`realtime_kick: false`, `gui_app/alignment.py`, `2_align.py`)
  re-encodes to the common frames afterwards. A replace refuses while a camera
  ended early, started late or stopped for more than 1 s, unless that camera is
  excluded (`--exclude`, or `RETIRED.json`) or `--truncate-to-shortest` is
  given. A replace decodes with `-fps_mode passthrough` and refuses when a
  camera's decoded frame count is not the length of its `blockids.npy`. Anything
  that rewrites `blockids.npy` rewrites `stim_trace.csv`.
- A Basler 16-bit block ID wraps at 65535 (about 11 minutes at 100 fps). Every
  unwrap uses one rule, a drop of more than half a period is a wrap
  (`frame_sync.unwrap_one`, `frame_sync.unwrap_blockids` and
  `alignment._unwrap_blockids`). A FLIR 16-bit frame ID is
  unwrapped in the backend from the device clock, so a trigger ignored at a
  wrap is a gap there.
- The trigger board starts only when every camera is armed. The start waits in
  `wait_until_ready()` and is refused when a camera has not armed after
  `READY_TIMEOUT_S`. It calls `mark_board_starting()` immediately before
  `start_triggers`, and refuses when any camera counted a frame before that
  (`frames_before_barrier()`). A camera armed after the first trigger counts its
  block IDs from a later trigger than the others, and its `blockids.npy` and
  the rate check both look clean.
- With `trigger_source: external` the host cannot start the source.
  `ExternalTriggerSource.close_barrier()` watches the armed cameras, marks the
  barrier and refuses the recording if any camera retrieved a frame before the
  operator is asked to start the source. A source already running during arming
  gives each camera a different first pulse. This mode opens no serial port,
  refuses `serial_port`, `trigger_pins`, a non-empty `stim_safe_pins`,
  `board_fqbn` and `board_max_pin`, and runs no stimulation.
- A stall must not end the session. A recording camera re-arms after 25
  consecutive timeouts (`STALL_TIMEOUTS`, about 5 s), up to 5 times
  (`MAX_REARMS`). StartGrabbing restarts the block-ID counter, so
  `_resync_offset()` recovers the ordinal from the device clock and refuses when
  the gap is not within 0.25 of a period: a guessed ordinal is worse than losing
  the camera. A camera that cannot realign is retired, which keeps the
  survivors aligned.
- While every active camera is silent, with at least two of them active
  (`CameraManager._source_down`), a camera with frames waits
  `SOURCE_DOWN_WAIT_WINDOWS` stall windows of that silence and then re-arms as
  usual. One camera alone cannot tell its own stall from the source's, so a
  single active camera keeps its per-camera ladder. The window's alarm uses
  `CameraManager.source_silent`, which holds for one camera too. A stalled
  shared switch, NIC port or USB host needs the re-arm. Re-arms that run out
  while every camera is silent retire no camera. A camera with no frame since
  the triggers started is retired at its first stall. While every camera is
  silent, it waits instead.
- A preview camera that the SDK reports removed (the backend's optional
  `is_removed`), whose re-arm fails, whose `MAX_REARMS` re-arms stay silent or
  that will not start grabbing ends its preview and sets
  `GrabThread.lost_reason`. A silent preview re-arms after
  `PREVIEW_STALL_TIMEOUTS`. pylon gives up a GigE camera whose control link
  lapsed while the camera stays powered, and only a new open brings it back.
  The window (`_check_lost_cameras`) then closes and opens every camera
  through the profile-switch path, once it is IDLE with no busy cycle, camera
  operation, solve or editor flash running, and at most `RECONNECT_LIMIT`
  times in `RECONNECT_WINDOW_S`. A recording's threads never set
  `lost_reason`: they retire.
- A recording's kick-out losses reach `WARNINGS.txt` as one line,
  "Effective frame rate X fps (target Y).", once they pass
  `KICKOUT_WARN_FRACTION`. The counts go to `session_metadata.json` (`kickout`)
  and the detail to the log. Forced drops, the block-ID rate check and
  retirements keep messages of their own.
- Problems found once an acquisition is over (the finalize report, unequal
  videos, the post-hoc alignment's findings) go to `WARNINGS.txt`, the log and
  the status bar (`_note_session_warnings`), never to a dialog: the
  maintainer's choice. Dialogs that need the operator to act, such as a
  trigger board that did not confirm its stop, stay dialogs.
- The RAM check at each acquisition start either refuses the start, when the
  need exceeds what is available, or raises no warning. Running out of RAM
  mid-session loses frames. The launch hardware check warns separately when the
  computer has less than 16 GiB in total.

## FLIR backend

[docs/FLIR.md](docs/FLIR.md) is the bring-up guide for FLIR cameras.

- `FlirBackend` runs a free-run self-test at open. It refuses a camera whose
  device clock reads 0, does not increase, restarts at each start, or runs in a
  unit it cannot convert to nanoseconds. The same test asks whether the frame
  ID restarts at 1 (or 0) at each start and steps by 1. Under the default
  `camera.flir.block_id_source: auto`, a camera whose frame ID fails that test
  is aligned by its count of trigger edges (the CounterValue chunk) instead. It
  is refused only when it has no CounterValue chunk either, or when
  `block_id_source: frame_id` is forced.
- `FlirBackend` never executes `TimestampReset` or `TriggerSoftware`. Every
  image is released before `EndAcquisition`, and in a recording the grab loop is
  what releases each one.
- `camera.trigger.overlap` defaults to `ReadOut`. A camera that does not overlap
  exposure with readout ignores a trigger that arrives during readout, and an
  ignored trigger consumes no frame ID.
- The trigger witness counts edges on the trigger line (Counter0) and the
  exposures the camera started (Counter1). Edges minus exposures goes to
  `WARNINGS.txt`, and in `frame_id` mode a nonzero count means a misaligned
  camera.
- The witness never reports a clean camera from counts it cannot prove.
  Counters that do not count, reads that disagree and edges it could not place
  each write the no-witness or the not-proven sentence. Do not turn one of those
  into silence to quiet a false alarm.
- A counter narrower than `2**31` is trusted only while the frames and the stall
  re-arm down-time edges stay under half its period. Past that, the witness
  writes the limited-witness sentence and gives no count.
- A camera with no witness sentence is still not proven aligned in the cases
  the `flir.py` module docstring lists:
  - a trigger ignored between the arming inside `BeginAcquisition` and the
    first read after it;
  - an exposure that starts later than the `TriggerDelay` plus one register
    read at a re-arm;
  - a narrow counter that ignored a whole multiple of its period (the rate
    check reports it);
  - two counters that count the wrong events but agree;
  - a `frame_id` camera without an edge counter.
- A 16-bit wrap is decided from the device clock, never from the first raw ID
  after it. A re-arm's witness window ends after `BeginAcquisition` returns.

## NVENC

- The driver caps concurrent NVENC sessions, and the cap is often what limits
  the camera count. Probe it (`nvenc.probe_max_sessions`) and never hardcode it.
  `EndEncode()` does not free a session, the destructor does, so encoders are
  released with `_EncoderThread.release_encoder()`. NVENCSTATUS 21 is the
  session limit: never descend a keyword fallback ladder on it, and keep the GOP
  keys (`gop`, `idrperiod`, lowercase) on every rung.
- The quality reaches PyNvVideoCodec as `constqp` in NVENC's "P,B,I" order
  (`nvenc.constqp_value`: P at `quality`, I three finer, B three coarser),
  never as `qp`, which the library ignores. `quality: 28` gives the stream the
  library writes by default. The launch preflight proves the quality from the
  bitstream (`nvenc.qp_is_honoured()`), as it proves the GOP. Every rung also
  passes `fps`. Without it the stream's timing says 30 fps and the remux gives
  the last frame 1/30 s. The mp4's average frame rate then reads under the
  real one, and OpenCV's frame-index seeks land late: one frame from about
  5,000 at 100 fps, two from about 13,000. `gui_app/retime.py` rewrites a
  video recorded that way without re-encoding, and replaces it only once
  every picture is proven unchanged.
- Prove the GOP from the bitstream (`nvenc.gop_is_honoured()`, run by the launch
  preflight). PyNvVideoCodec ignores keywords it does not know, so a misspelled
  key (`gopLength`, `idrPeriod`) gives one IDR for a whole recording while the
  code reads as correct. The default path stream-copies `stream.h264`, so `-g`
  on the ffmpeg writers cannot repair it.
- Every video the rig writes stores the camera's Mono8 values as the luma,
  unchanged from 0 to 255. It declares full range with BT.709 primaries,
  transfer and matrix, in the stream and in the mp4's `colr` box
  (`ffmpeg_cmd.full_range_args`, `ffmpeg_cmd.realtime_remux_args`). A video
  that declares no range is read as 16 to 235 and stretched by every reader.
  Chrome, and so LUC3D, needs all three declared. `gray` into `yuv420p`
  without the explicit `scale` squeezes the values into 16 to 235, and
  without `setparams` the encoder leaves primaries and transfer unknown.
  Videos recorded before the description was written declare none, and
  `retime` leaves that as it is.
- Every mp4 the rig writes carries `-movflags +faststart`, and every mp4 it
  re-encodes carries `-g <fps>`, so it loads and seeks in the browser labeler
  (LUC3D). Without `-g` a re-encoded file can hold one IDR. Without
  `+faststart` the player reads the whole file before frame 1. Build writer
  commands from `gui_app/ffmpeg_cmd.py`: `h264_encoder_args` plus
  `mp4_container_args` for a re-encode, `realtime_remux_args` for the remux.
  The remux copies `stream.h264`, so its keyframes come from the encoder's
  GOP, which the previous rule proves.
- The encoder does not copy frames to the GPU with the GIL held. On the `host`
  path PyNvVideoCodec's `Encode()` uploads each NV12 frame with the GIL held,
  0.5-1.1 ms per call on the reference rig, and starves a grab thread until its
  camera drifts hundreds of frames behind. The profile default is
  `nvenc_upload: pinned` with `nvenc_context: shared`: `PinnedUploadEncoder`
  copies the frame into page-locked staging buffers with numpy, which releases
  the GIL, and the driver uploads it by DMA on the encoder's stream.
- Never synchronize the encoder's stream from the host. The stream also carries
  NVENC's own work, so a host synchronize drains the encoder's pipeline every
  frame and spins a core. A staging buffer is reused only after the CUDA event
  recorded behind its last `Encode` has completed, and every driver call is
  bracketed by a push and a pop of the encoder's context.
- The pinned path relies on PyNvVideoCodec queuing its copy on the stream it is
  given, which the library does not document.
  `nvenc.pinned_upload_matches_host(width, height, context)` proves it: it
  stalls the stream, rewrites the staging buffer during the stall and compares
  the bitstream with the host path's. The launch preflight runs it when the
  profile asks for `nvenc_upload: pinned` and NVENC is available, at launch and
  after a profile switch, at the recording's frame size. Any answer but True
  means record with the host upload. The check first asks whether every stall
  still held the stream at its rewrite. An attempt where one had ended decides
  nothing, because the copy then reads the inverse picture on a sound build
  too. It repeats on a fresh encoder with a stall `_CHECK_STALL_GROWTH` times
  longer, up to `_CHECK_ATTEMPTS` attempts. A busy host at launch delays the
  rewrite past a 20 ms stall. The process's one pinned warm-up encode
  (`nvenc._warm_pinned`) decides for the whole process: if it fails, every
  later encoder gets the host upload (`upload_stats()["pinned_disabled"]`). A
  pinned setup failure falls back to the host upload for that encoder only,
  with a `WARNINGS.txt` line. A recording encoder whose `Encode` fails takes the
  path of any encoder failure (flush, then spill that camera's frames raw) and
  leaves the pinned path on for the others. In a working tree that has the
  local-only suites, also run `test_nvgil.py --gpu` after a PyNvVideoCodec or
  driver update.
- In the window, the profile reaches `nvenc` only through
  `hardware_check.configure_nvenc_upload`, at launch and after a profile switch,
  before any encoder exists and before the GOP check. A capture worker applies
  the choice its parent sends when it arms. `nvenc_context: own` needs free GPU
  memory for one extra context per camera (`own_context_headroom`). Without that
  memory the shared context is used, with a warning.
- A `PinnedUploadEncoder` counts itself closed only after its buffers, stream
  and context are freed, and the teardown line reads that count's snapshot. A
  leak warning at teardown is therefore real.

## Exposure and the limiter

- Basler: exposure and gain live in the `.pfs`. In trigger mode the camera's
  frame-rate timer starts after exposure ends, so the shortest interval between
  frames is exposure plus 1/AcquisitionFrameRate. `set_triggered` sets
  AcquisitionFrameRate to the profile's `trigger_rate_limit`, so the ceiling is
  `1e6/fps - 1e6/trigger_rate_limit` (`BaslerBackend.exposure_ceiling_us`). A
  trigger inside the interval is ignored. On the reference rig (100 fps, limit
  165) an exposure past 3.94 ms makes every second trigger skip.
- `camera_manager.apply_exposure_gain()` runs at every acquisition start. With
  `exposure_us=None` (a recording) it re-applies the `.pfs` baseline captured at
  open, so a calibration exposure cannot leak into a recording. With a value (a
  calibration) it applies that value. It clamps to 90% of the backend's ceiling
  and logs `CLAMPED from ...`, so read the `[camN] exposure=` line instead of
  assuming the `.pfs`. The line names the backend's `CEILING_BASIS` when it has
  one.
- A backend's `RefusalException` from `exposure_ceiling_us` refuses the start
  (`AcquisitionStartRefused`) before any exposure is written. Keep it a refusal:
  a recording made anyway skips triggers or drops frames.
- FLIR: settings come from the profile's `camera:` block and the user set it
  names. There is no `.pfs`, and `pfs_path`, `trigger_rate_limit`, a
  `gige_driver` other than `auto` and the `gev_*` fields are refused. The
  ceiling is the camera's own ExposureTime maximum at the frame rate, and
  opening refuses an exposure above 90% of it. `backend.open` receives
  `frame_size` and `frame_rate` only when its signature names them. The Basler
  open is called with `(device, pfs_path, max_num_buffer)`.
- Reference-rig recording exposure and gain are 3000 µs and 6 dB. Lower values
  crush the histogram, and about 7x total clips about 13% of pixels. Prefer more
  IR light, then exposure, then gain. Check any change on a recording: the
  preview free-runs at 30 fps with 33 ms of headroom, so a too-long exposure
  shows only once triggered.
- Keep `trigger_rate_limit` at 165 on the reference rig, never 0. The limiter
  paces each camera's readout across 6.06 ms. Without it every camera bursts
  after the shared trigger, and marginal links lose 8-15% of frames in
  transmission. The exposure ceiling therefore stays, and is not worth buying
  out until the network has margin to spare.

## Thermals

- A camera that reports its shutdown temperature (`temp_shutdown_c`) alerts at
  that temperature minus the profile's `thermal_warn_margin_c`, and always in
  the camera's own error state. The camera's Critical status alone does not
  alert. Thresholds come from the camera, never from code. A camera that reports
  no shutdown point is judged by its own status, and one that reports neither
  cannot be judged. The log says which case applies.
- Never write `BsliDeviceTemperatureOverwriteEnable` or
  `BsliDeviceTemperatureOverwriteValue`. They fake the reported temperature and
  defeat the camera's own over-temperature shutdown.
- The reference rig sets `thermal_warn_margin_c: 2.0`, so its cameras, which
  shut down at 81 C, warn at 79 C. Start a rig measurement only with every
  camera at 78 C or less, and abort at 80 C.

## Calibration

- `board_legacy: true` in a board config selects the pre-OpenCV-4.6 ChArUco
  layout of the physical 3dpose board. Without `setLegacyPattern(True)`, the
  OpenCV 4.7 `CharucoDetector` finds 0 corners and reports nothing wrong. Both
  call sites go through `charuco.apply_legacy_pattern()`, which raises instead
  of skipping. Other boards default to false.
- `opencv-contrib-python>=4.7` is pinned in `pyproject.toml`, never in a PEP 723
  header on `1_calibrate.py`. OpenCV renamed `chessboardCorners` to
  `getChessboardCorners()` between 4.6 and 4.7, and the solve runs in the
  project environment so an offline rig never resolves a second one.
- The HUD counts a camera's presence in a tick by ArUco markers. Counting its
  own interpolated ChArUco corners is stricter than calibration needs and
  starves oblique cameras. A pair's co-detection counts only when its two
  views share `charuco.MIN_CORNERS` ChArUco corners, each view holding that
  many, which is the view the solve pairs (`shared_views`). Both sides
  interpolate through `charuco.interpolate_corners`. Counted by markers, the
  reference rig's weakest cut read connectivity 44.9 at READY while the solve
  paired none of its views and dropped four cameras.
- The Focus window (`widgets/focus_window.py`, `focus_worker.py`) opens only
  at IDLE, outside a busy cycle and a solve (`_focus_refusal`). `_begin_busy`,
  Solve and quitting close it, and it joins its worker before it emits
  `closed`. A busy cycle reopens or arms the cameras, and a solve holds every
  core. It turns `set_keep_full` on while open, and off at close unless the
  coverage HUD runs. It reads full frames only, never the decimated preview,
  which hides the blur it measures. While it is open the main window's panes
  stop repainting (`_refresh_displays`) under a pause notice: the window shows
  the selected camera itself.
- The Focus window shows the selected camera's whole view, shrunk in the
  worker (`view_of`, `VIEW_MAX_WIDTH`), with the decoded markers' bounding
  box. Its framing never follows the detections: a crop that did jumped and
  flickered whenever few markers decoded. Its totals come from the board
  object (`FocusEngine`), so any board the profile names counts its own.
- The Focus window's counter is markers decoded. Blur stops the code cells
  decoding before it widens an edge, so the count separates a soft lens from a
  sharp one where an edge width does not. Sharpness and marker confidence
  rank one camera's own readings with the board still. Both change with the
  board's distance and angle, and a camera keeps its best sharpness only at
  its best marker count, because the score is taken over the decoded markers.
- `READY` needs `min_per_cam_shared` co-detection ticks per camera, one
  connected coverage graph (`min_edge` co-detections on shared corners make a
  pair an edge), and
  `MIN_GRID_CELLS` of the 2 x 2 view grid per camera. One connected component is
  enough: the board is one-sided, so opposed cameras never co-detect. `READY`
  counts one per camera per co-detection tick, and its thresholds stay at most
  about twice the solver's frame caps.
- `READY` also needs the graph's algebraic connectivity
  (`board_detector.spectral_cut`) at `calibration_min_connectivity`, and each
  view test the profile sets (`view_shape`: fill, board size, tilt). All are off
  at 0. The view tests count only co-detection ticks, because the hinted solve
  decodes no other frame. `READY` latches, so every term stays monotone.
- The solve keeps the largest connected component. Every per-camera figure can
  read satisfied while the graph is several components, and the HUD's
  `groups N/1` shows it.
- Co-detection hints and pairing use block IDs, not frame indices: after one
  missed trigger, frame i is a different trigger on that camera.
  `codet_frames.json` is format 3.
- `1_calibrate.py` passes a view to `cv2.calibrateCamera` only when its corners
  determine a homography (`_homography_ok`). A view whose corners lie on one
  board row makes calibrateCamera assert and would end the solve. An OpenCV
  error while fitting one camera fails that camera only.
- A pair is graded by its error under the calibration being written
  (`final_pair_rms`: the board fitted to each shared view with the lenses and
  poses held). Below `RMS_GOOD_PX` (1.5 px) it is good, and from
  `RMS_POOR_PX` (3.0 px) up it is poor and warned about. The plot, the pair
  warnings and `poorly_placed` read it. The pair's own stereo fit builds the
  tree and stays in the report as `stereo_rms`. One that failed while the
  calibration fits the pair is a log note only. Graded by its fit, such a pair
  read as 265 px in a calibration that fits it at 0.47 px. A two-view
  triangulation cannot grade a pair: a camera moved along the pair's baseline
  leaves the epipolar geometry, and so that error, unchanged.
- A camera with more than 60 views has them judged against a reference fit.
  The final lens fit takes `INTRINSICS_FINAL_FRAMES` views spread through the
  take from those the reference reprojects within `INTRINSICS_OUTLIER_FACTOR`
  times the median view's error (and at least `INTRINSICS_OUTLIER_FLOOR_PX`),
  unless fewer than `INTRINSICS_MIN_FRAMES` remain. It solves with
  `CALIB_USE_LU` from two starts, the reference fit and OpenCV's own guess,
  and keeps whichever reprojects the median view closer. A long take holds
  misdetections and pose flips, and farthest-point sampling picks them first:
  picked from every view, they pulled two reference-rig focal lengths off, by
  a factor of 1.7 and a factor of 3. A 60-view farthest-point pick of the
  clean views still moved the lens fits enough to double the triangulated
  error of the reference rig's best calibration. Either start alone can go
  wrong: OpenCV's guess put one reference-rig focal length at 1824 against
  1424, and a reference fit that was itself off took a test take's to 22.
- The reference is whichever of two first fits reprojects the median view
  closer (`_reference_fit`): one on 120 views spread through the take, one on
  the pose-diverse pick. Either can be dragged off by the views it holds.
  Over 27 reference-rig lens fits, the spread fit was off on three and the
  pick on two, and the median view chose the sound fit every time. Both first
  fits solve with `CALIB_USE_LU`, which on 120 views runs about 50 times
  faster than the default SVD and leaves out the same views, give or take
  one.
- After the tree, `refine_jointly` fits every lens, every camera pose but the
  reference camera's, and every board view to every corner two or more cameras
  saw (Levenberg-Marquardt with the views eliminated by a Schur complement).
  The chained poses alone carry each link's error to every camera beyond it,
  and nothing in the chain corrects it. The refinement keeps the reference
  camera's frame and the board's scale, scores the chained solve on the same
  corners first, and replaces it only when its cameras are finite and its
  median error is lower. Like the floor step it never fails the solve: an
  error or no gain keeps the chained poses with a warning. It runs before the
  floor step, which then works on the refined poses.
- The refinement's first round keeps every corner, with only the Huber loss
  limiting each one's pull. A camera the chain misplaces has all of its
  corners beyond any cut-off. A round that fits none of them holds that camera
  where the chain put it. The other cameras still lower the median, so the
  refinement is accepted with that camera wrong.
- Judge a solve by `refinement`'s medians and the pair errors under the
  calibration, not the stereo fits. The tree's links and each pair's
  `stereo_rms` describe the chained stage. There, a small change in one lens
  fit can move the tree to another pair and nearly double the chained error,
  while every stereo fit stays the same.
- The report names every camera it cannot vouch for (`poorly_placed`). One is
  a lens fit above `INTRINSICS_RMS_WARN_PX` or with a focal length outside
  `INTRINSICS_FX_WARN_FACTOR` of the median. The other is the smaller side of
  each tree edge that is poor under the calibration. The status bar shows them
  as `unreliable:`.
- After Solve, only a finding that recommends recalibrating raises a dialog
  (`calibration_worker.recalibration_reasons`): a dropped camera, an
  unreliable one, or a serial mismatch (`serial_mismatch` in the report).
  Every other warning goes to the log and the calibration's `session.log`,
  the maintainer's choice.
- The floor step runs only when the calibration's `session_metadata.json` has
  `floor_from_final_second` (the sidebar's Flat final second). It puts Z = 0 on
  the board lying still at the end of the take, with Z towards the cameras.
  It never fails the solve: a moving board, no view or an error skips it with
  a warning, and the reference camera's frame stays.
- The window pauses the preview for the whole solve
  (`_pause_preview_for_solve`). Every preview grab thread stops before the
  solve starts (`CameraManager.pause_preview`), and the cameras stay open but
  send no frames. `resume_preview` restarts them when the solve ends, and a
  preview that will not restart reopens every camera. The solve's corner
  detection saturates memory bandwidth. That stretches the NIC's receive DPCs
  until camera packets are lost and pylon gives cameras up as removed, and a
  DPC preempts every thread, so no priority protects a streaming preview.
  `_solve_running()` holds from the pause to the preview's return, so every
  gate the solve shuts stays shut until the cameras stream again.
- The solve runs below normal priority (`run_below_normal` in
  `1_calibrate.py`), and the detection workers it starts inherit it, so the
  window stays responsive. While a solve runs, the window logs a
  `[solve-watch]` line each second (`gui_app/solve_watch.py`): CPU load, the
  busiest CPU's DPC and interrupt share, free RAM, and `preview paused` or each
  camera's preview rate and new failed grabs.
- The best calibration comes from full videos of every camera (sleap-anipose).
  The GUI's Solve and `1_calibrate.py` fit a subsample: faster, less accurate.

## Optostim

The node editor (sidebar, Stimulation) compiles a block graph into the Arduino
sketch. `gui_app/widgets/stimulation_window.py` holds the canvas and its UI, and
`gui_app/stim_compiler.py` turns the graph into the `.ino` with pure functions
and no Qt.

- The stim board is the camera trigger board: an Arduino Mega-class board on the
  profile's `serial_port`, whose sketch runs the TTL trigger protocol and a
  non-blocking stim state machine. Stimulation needs `trigger_source: board`.
- `allStimLow()` is the first statement in `setup()`, before `Serial.begin()`.
  `setup()` blocks on the handshake, so a later call leaves the pin floating,
  and a powered laser driver reads a floating pin as ON. The pins come from the
  profile's `stim_safe_pins` (`[51, 53]`, the gate and the laser, on the
  reference rig, and `[]` on 3dface). Never hardcode pins in
  `stim_compiler.py`.
- The sequence is compiled into the `.ino`, not sent over serial, so an edit
  does nothing until Apply (arduino-cli compile and upload). Record refuses a
  canvas that was never applied, a canvas edited since the last Apply, and an
  empty canvas while an earlier Apply still holds a paradigm. Test asks to
  upload a changed canvas and refuses after a failed Apply.
- Two sketches are held and swapped per acquisition type (`_sketch_for`,
  `_ensure_sketch_for`). Calibration always gets the recording-only sketch, so a
  calibration can never activate stim. `_session_stim_ino` belongs to the
  session and is never saved, so stim is opt-in per launch through Apply. Derive
  whether the board holds a paradigm from `_sketch_for` and `_session_stim_ino`.
  A separate flag drifts from the board.
- The bolt beside Record shows `MainWindow._stim_armed()`: whether the sketch
  `_sketch_for` gives a recording differs from the one it gives a calibration.
  An Applied empty canvas compiles to the recording-only sketch, so it arms
  nothing and the bolt stays off. The window refreshes the bolt after every
  Apply and profile switch and keeps no flag of its own.
- `updateStim()` does no floating-point math. The compiler resolves period and
  pulse width to integer microseconds (`block_timing()`), because an AVR float
  divide (about 30 µs) inside the trigger busy-wait blurs the ±0.35 µs edge
  timing. Every train-or-constant decision, `stim_trace` included, goes through
  `stim_compiler.drive_mode()` on those integers. `test_stim_compiler.py`
  asserts that no float reaches the sketch.
- A pulse width at or above the period means constant ON. A rule that calls it
  invalid holds the laser LOW for the whole recording.
- `_extract_chains` stays cycle-safe: a revisit closes the loop through
  `loop_to`. A pure loop has no source, so it must be pinned or it compiles to
  nothing.
- An Ending block stops the recording. A loop keeps running, so bound it with a
  parallel timer chain. Two chains on one pin fight over it, so
  `pin_conflicts()` blocks Apply and Test and `compile_ino` refuses it. Zone
  blocks of different zones are the one exception (Closed loop).
- A stim block on a camera trigger pin (the profile's `trigger_pins`) injects
  edges into one camera and breaks block-ID alignment with no trace. Pins 0 and
  1 garble the serial link and the RDY ack. `compile_ino` raises for both, so
  such a sketch is never generated.
- Every recording writes `stim_paradigm.json` and `stim_paradigm.ino` into its
  folder. `matches_uploaded_firmware: null` means nothing was uploaded that
  session, so the match is unknown. `stim_trace.csv` is derived: it uses
  `t = (unwrapped_blockid - 1) / fps`, never the frame index, and cannot know
  whether the laser fired.
- The sidebar's Expected stimulation panel places the paradigm with
  `stim_trace.chain_progress` at that same `t`, from the newest displayed
  frame's block ID (`GrabThread.latest_bid`, through
  `CameraManager.latest_block_id`), never from a clock. It then lights the step
  `stim_trace.csv` gives the same trigger. A clock started at the arm runs
  ahead by the board's start-up time, and drifts. The panel shows the expected
  state only, because the board reports nothing back. The recorded time beside
  the state label (`MainWindow._tick_record_clock`) reads the same `t`, so it
  gives the videos' length and reads 0:00 until the first frame.
- The canvas scene grows to hold every block plus a margin
  (`StimCanvas._fit_scene_rect`), and the canvas shows scroll bars. A view
  scrolls only within its scene rect, so a block a loaded file placed past a
  fixed rect could be neither scrolled nor panned to.
- The fiber warning (`FIBER_NOTE`) stands under Apply while the editor is open,
  never in a dialog. Apply and an uploading Test flash the board, and a dialog
  is dismissed once and then not read again.

## Gate pins and collected folders

- `gate_pins` are trigger-board outputs held high from a recording's first
  trigger until its triggers stop, for a device that records on them (the
  reference rig's ultrasonic microphone, on pin 51). Every sketch a profile
  flashes carries its gate, so `stim_compiler.compile_ino` and
  `stim_compiler.recording_only_sketch` take `gate_pins`, and every caller
  with a profile passes them: `MainWindow._recording_only_sketch`, the
  Stimulation editor (`get_gate_pins`) and `probe_flir.py`. A sketch built
  without them drops the gate and has another identity. A profile without
  gate pins compiles byte-identical sketches, so no board is reflashed for
  the feature.
- The start command carries the gate as a field after the frame rate: 1 for a
  recording, 0 for a calibration (`MainWindow._gate_request`), and none from a
  Test or a probe. The sketch appends the gate's state to its RDY line, and
  `TeensyController.start_triggers` fails a start whose ack has another state
  or none. A gate raised for a calibration would make the device record it.
- The gate rises right after the first `camsHigh()`, and falls in the
  reconfigure branch right after `camsLow()`, which `loop()` reaches only at
  a period boundary. It is high for N - 1/2 trigger periods for N triggers,
  which is what lets a device's record of the line be aligned to the frames.
  No stim block may drive a gate pin (`forbidden_pin_uses()`), and an
  external trigger source refuses `gate_pins`.
- A gate pin floats while the board resets, like every pin. A device that
  reads a floating input as high records at each reset: two short files per
  flash on the reference rig's Avisoft recorder, one for the upload and one
  for the port reopening. Only a pull-down at the device's end prevents it.
- `collect_dirs` folders are collected by `gui_app/collect.py` from
  `_finalize`, for a recording only, and only after `_finalized` is set:
  before that a quit deletes the recording folder, and the moved files with
  it. A file moves when its modification time is at or after
  `_collect_since`, set just before the trigger source starts, so a file a
  sketch swap's reset left behind stays.
- A file moves only once it has gone `SETTLE_S` unmodified and its writer has
  let it go. On one volume that is a rename, which Windows refuses while the
  writer holds the file. To another volume it is a copy to a `.partial` name,
  checked, then the original deleted, then the rename. Never `shutil.move`:
  when the rename fails it copies, and copies a file still being written.
  Nothing is overwritten.
  What moved goes into `session_metadata.json` (`collected`), and every file
  left and every folder that gained nothing into `WARNINGS.txt`.

## Closed loop

A block ticked In zone pulses only while an animal counts for its zone: shapes
(polygons, rectangles, ellipses) drawn on one camera and named by a letter
of `stim_compiler.ZONE_NAMES`. The zones belong to the paradigm. The
Stimulation editor draws them in the zone editor (`widgets/zone_editor.py`)
and saves them with the blocks. `gui_app/closed_loop.py` tracks every camera
a zone is drawn on (the profile's `closed_loop` names the tracker) and sends
each zone's state to the board.

- The sketch reads zone bytes at the top of `loop()`, before the reconfigure
  branch: a zone's letter in capitals while a mouse is in it, in lower case
  while none is. It keeps one bit, and one watchdog, per zone a block uses,
  and consumes a letter for any other zone without acting on it. Any sketch
  without zone blocks takes the byte as the start of a command. Its
  `readPins()` then waits for a frame rate that never comes, so the board
  stops triggering in the middle of the recording. `send_zone()` therefore
  writes only while a start is in effect, the board's last ack named the
  sketch `arm_zone()` was given (`stim_compiler.sketch_has_zone`), and the
  zone is one that sketch keeps a bit for. Stop and close disarm.
- The reconfigure branch's own test consumes a zone byte at the head
  (`Serial.available() && !zoneByte()`), not a second `Serial.available()`.
  A byte arriving between the drain and that test would otherwise enter the
  branch, and `readPins()` would skip it and every zone byte after it,
  triggering nothing until the stop.
- The zone code is emitted only when a block is a zone block, so every other
  sketch is the same text, byte for byte, and no board is reflashed for it.
  Zone bytes are letters, and start and stop commands are digits, commas, a
  minus sign and a newline.
- The board drops a zone `ZONE_WATCHDOG_MS` after that zone's last byte, and
  every zone at each start and stop. The window resends each armed zone's
  state once `RESEND_S` has passed since its last byte, whether or not a
  frame came, and turns a zone off once its camera has not been tracked for
  `lost_s`. The resends are kept per zone, so a busy camera cannot starve a
  zone on another. They run on the tracking thread, so an inference longer
  than the watchdog lets the zones lapse, which the record counts.
  `end_recording()` sends a last `out` per zone before the board's stop, and
  holds the loop's lock across each send, so no `in` follows it.
- Outside its zone a pulse in flight finishes and the pin then holds low. The
  period anchor is held one period old, so a mouse entering fires at once
  when a full period has passed and never sooner: re-entry cannot raise the
  rate above the block's frequency. No float reaches `updateStim()`.
- Chains may share a pin when every block of theirs that drives it follows a
  zone, and each zone on it belongs to one chain (`pin_conflicts()`). The
  pin then goes to the zone entered last of those that hold an animal. The
  sketch numbers each zone's entries in `zoneByte()`, and every other zone
  block on the pin yields it as if its zone were out. Taking the pin over, a
  block also waits while another chain holds it HIGH, or while the pin's
  last rise by another chain is younger than the taking block's period. A
  hand-over then never cuts a pulse short, and never pulses the pin faster
  than the block taking it over. Every rise goes through `raisePin()`, which
  keeps that last rise per shared pin, not per chain. A chain that has
  finished or moved to another pin still counts, and rises on other pins
  never do. The rise is kept no older than the longest period on the pin,
  so a `micros()` wrap cannot revive it. On a shared pin a block's end
  writes LOW only from the chain holding the pin HIGH, so it cannot cut
  another chain's pulse. A sketch without a shared pin keeps the text it
  had, byte for byte. Two animals in two zones on one pin leave the older
  zone without pulses until the newer one empties.
- `stim_trace.SharedPinModel` traces the same hand-overs, and
  `stim_trace.pin_owners` is the rule the trace and the Expected stimulation
  panel share. The entry order is the order of the `in` events in
  `closed_loop.json`, which the window logs as it sends the bytes.
  `ClosedLoop.snapshot()` carries it live as `entered`, counted at the same
  events, a watchdog lapse's re-entry included. The board counts block
  lengths in `millis()`, which runs up to 1 ms ahead of the trigger clock
  where it reads zone bytes. A train keeps the clock of whatever set its
  phase, and its rises fall a poll or two early on it. So the model puts
  step boundaries `_MS_LEAD` early, and a rise due at a boundary on its own
  clock comes first.
- `send_zone()` never waits for the link. A start or stop holds it for
  seconds, and a skipped update is covered by the next one or the watchdog.
  It logs a refusal only when the reason changes: it runs many times a
  second.
- The tracker runs in its own process (`tracker_worker.py`), started with
  `closed_loop.python`, and imports nothing from `gui_app`. Its GPU runtime
  and its Python work stay out of the capture process, where the GIL is the
  scaling wall. Its stdout carries only protocol lines. Everything else goes
  to stderr, which the window logs. The frame travels through shared memory,
  and one worker serves every tracked camera in turn.
- Each tracked camera's grab thread publishes a full-resolution copy at most
  `rate_hz` times a second (`GrabThread.set_tap`), as one tuple of frame,
  block ID, sequence number and grab time. It copies into `TAP_BUFFERS`
  arrays in turn, which the camera manager makes once per camera with every
  page touched: a new array per tap would take its first-touch faults in the
  grab loop. The camera manager keeps a tap per camera with its owner, so
  every later preview and acquisition's threads take it again, and only the
  loop that set a tap can stop it. Nothing else is added to the grab loop
  for tracking. The cameras tracked are those the zones are drawn on, plus
  any the zone editor shows (`ClosedLoop.watch`).
- The model takes one gray channel: a frame stacked with a whole-session
  background and a later frame's motion, as the 14t detector takes, cannot be
  built live. A sleap-nn 0.1 export marks nearly every slot valid, and a
  0.3.5 export drops peaks at or below its baked peak threshold (0.2 by
  default) as `centroid_vals` -1e9. So the worker keeps every positive
  confidence, `min_confidence` is the window's filter, and `closed_loop.csv`
  keeps every detection the model returned, so a recording can be scored
  again. The model ships as an
  `.onnx` file: a TensorRT engine runs only on the GPU type and TensorRT
  version that built it. With `runtime: tensorrt` the worker builds the
  engine from the `.onnx` on the rig, in a folder of `engine_cache`
  (`tracker_worker.engine_folder`). The folder is named after the GPU, the
  versions of onnxruntime and TensorRT, the model's checksum, the precision
  and the input shape. A change of any of them builds afresh instead of
  loading a stale engine. The input's free dimensions are fixed to one
  padded frame for that build. A worker whose session did not get the
  TensorRT provider refuses to start rather than run on CUDA.
- A top-down export (centroid and centered-instance models together) also
  gives `peaks` and `peak_vals`. The worker adds each detection's keypoints
  as a fourth item, one `[x, y, confidence]` or None per node, None where
  the export's peak threshold left NaN, so no NaN crosses the pipe. Node
  names come from the export's metadata (`tracker_worker.export_metadata`),
  and the ready line carries them as `nodes`. The export's centroids are the
  centroid model's, so a zone on the default rule decides as the centroid
  model did. The rig's pose export fails in TensorRT fp32 on the RTX 5080
  (CUDA 716, misaligned address, at the first run), so it runs in fp16.
- Which animals count for a zone is its pose rule (`gui_app/pose_rules.py`),
  named on the zone (`Zone.pose`, None for `DEFAULT_RULE`, which tests the
  centroid). A zone on the default rule writes no `pose` key, so older
  paradigm files and records read as before. Rules run in the window's
  process, on the loop thread under the loop's lock, for every confident
  animal of every tracked frame, so a rule must be quick and never wait. A
  rule that raises counts that animal out (`ZoneLogic.rule_errors`) and the
  record counts it: an exception that reached the loop thread would end it
  and leave the zones to the watchdog. A zone whose rule no file defines
  counts nobody (`_NO_RULE`). Record refuses it, and a rule whose `nodes`
  the model lacks (`ClosedLoop.rule_problems`), since either zone would
  never turn on.
- The rule file (`closed_loop.pose_rules`) is the lab's own code, run in
  Panopticon's process. `pose_rules.available` reads it again only when its
  modification time or size changes, and a file that fails leaves the
  built-in rules and its error. A changed file takes effect at
  `ClosedLoop.set_zones`, which Record's refusal check and the arm both
  call, so a recording runs the rules its check passed. Built-in rule names
  cannot be taken by a file.
- Zones are never restored at launch: they decide what reaches the board,
  and the arena moves between sessions. They travel with the paradigm's file
  (Save and Load), and `closed_loop.zones_from_dict` refuses zones drawn on
  another frame size or on a camera the rig lacks. The editor locks itself
  while a recording sends (`_ZoneHost.locked`), and each recording's log
  keeps the zones it started with. Apply records which zones the applied
  blocks follow (`_applied_zones`). Those are what Record sends and what the
  preview outlines. A zone's shapes can change without a new Apply, because
  the board holds only its letter.
- Apply refuses a zone block whose zone has no shapes. Record refuses an
  applied paradigm with zone blocks unless the profile has `closed_loop`,
  every zone it follows has shapes on an open camera, the tracker is
  running, and every zone's pose rule can run (`_closed_loop_refusal`). Without them a zone stays off, and the
  recording would be labelled with a paradigm whose zone blocks never ran.
- A loop that a recording sends through is never replaced, even once it has
  stopped (`_ensure_closed_loop`): its log is the recording's record. A loop
  whose worker died ends its thread and its taps, and is started afresh no
  sooner than `CLOSED_LOOP_RETRY_S` later, so a tracker that cannot start is
  not relaunched on every refresh. At quit the zones stop before the board
  stands down, and the tracker closes after it, without waiting.
- Zones are drawn in saturated colours, one per letter
  (`closed_loop.ZONE_COLOURS`), and tracked mice in lime. Never white or
  black: both vanish on the cameras' views.
- The finalize writes `closed_loop.csv` and `closed_loop.json` before
  `stim_trace.csv`, whose zone steps read the events. With a pose model it
  writes `closed_loop_poses.npz` too: every detection's keypoints, keyed by
  its row of `closed_loop.csv` and its place in that row's detections, so
  `pose_rules.read_recording` can replay a rule on the recording. A zone step's pulses
  follow the sketch's anchor (`stim_trace.ZoneModel`): re-entry within a
  period keeps the old phase, and a pulse running at an exit finishes.
  `zone_<letter>_in` and a zone step's pulses are expected, not observed: an
  event's block ID comes from the host's clock, a trigger or two from when
  the board acted. A paradigm without zone steps keeps the trace's columns.

## Serial and laser safety

- A computer may have no profile chosen: nothing remembered, or a remembered or
  `--profile` name that does not load. The window then opens no camera and no
  serial port, runs no hardware check and flashes nothing until the operator
  chooses a profile in the dropdown or with `gui.py --profile NAME`. The choice
  is remembered. Never fall back to another profile: it names another rig's
  port and pins, and its sketch holds none of this rig's pins low.
- Never suppress the DTR reset (`dtr=False` or `rts=False` before `open()`). The
  board then ignores the config and emits no triggers. The reset returns the
  sketch to `setup()` with an empty receive buffer. The flash during the reset
  is handled by keeping the connection open.
- Each board has one long-lived `TeensyController`, claimed eagerly at launch
  (`_warm_serial()`) and reclaimed eagerly after every Apply, failed or not
  (`_on_upload_done` after `release_serial_port()`). A lazy open moves the reset
  flash into the first recording.
- The board resets, and every pin floats, whenever its port opens or it is
  flashed. [docs/WORKFLOW.md](docs/WORKFLOW.md#when-the-board-resets) lists the
  cases for the operator. It resets:
  - at launch, and when a profile is first chosen on a computer or moves the
    board to another port;
  - at every Apply, and at a Test that uploads a changed canvas;
  - at every Calibrate or Record that swaps sketches (`_ensure_sketch_for`).
    While a paradigm is Applied, that is each Calibrate and the Record after it;
  - at the first Calibrate or Record after a failed launch flash, and after a
    same-port switch to other `trigger_pins`, `stim_safe_pins` or
    `gate_pins`;
  - at the first Calibrate, Record or Test after the port could not be opened
    or reclaimed;
  - at a start that gets no ack (branch 2 below).
- Every exchange with the board holds the controller's lock. `board_id` is
  cleared on every open and at the start of every ack wait.
- Every start is confirmed by an `RDY <n_cams> <fps> <id>` ack, with the gate's
  state after it from a sketch with gate pins, because a start can land in
  `loop()`'s reconfigure branch instead of a fresh `setup()`.
  `start_triggers()` returns a bool:
  1. ack: proceed;
  2. no ack: reset and retry;
  3. still no ack from a board that has never acked: assume pre-RDY firmware
     and proceed;
  4. no ack from a board that has acked before: return False and roll the
     cameras back.

  Telling branch 3 from branch 4 is what keeps an empty session from being
  recorded. `test_serial_handshake.py` pins all four.
- The retry (branch 2) is skipped when the owner stops or closes the link during
  the first attempt or the reopen, and when the caller's `may_retry` veto
  returns False. Every caller that starts the board under armed cameras (the
  GUI, `probe_lag.py`, `probe_flir.py`) passes a veto that refuses once any
  camera counted frames, on any firmware. The exception is the local-only
  `probe_lag.py --no-ready-barrier`, which passes none (see Measurement
  discipline). The reset restarts the board's trigger count but not the
  cameras' block IDs.
- Closing the GUI never leaves the board triggering, a paradigm running or the
  laser on. Quitting always calls `stop_and_close()`. Under the controller's
  lock and after any start in flight, it stops the board if the link is open,
  closes the link and retires the controller, so `open()` refuses afterwards.
  It warns when a start went out and no stop was confirmed. `stop_triggers` and
  `_rollback_acquisition` never infer success from port state: `is_open` stays
  True after an unplug. `_rollback_acquisition` returns a dict for the dialog.
- A profile switch to another serial port, or to `trigger_source: external`,
  sends the old board `stop_and_close` on the old profile's pins and shows a
  stop it cannot confirm.
- `probe_flir.py` starts the board only when the board reports the
  recording-only sketch for the profile's pins, and stands it down in a
  `finally`. Keep that check: another sketch may start a paradigm with the
  triggers.
- A pulldown does not gate the reference rig's laser. The CNI PSU-III's MOD
  input has an internal pullup far stronger than 6.8 kΩ, and a resistor stiff
  enough to beat it would exceed the Arduino's 20 mA per-pin limit. For a hard
  gate use the PSU interlock, or a normally-closed relay across MOD and GND held
  open by a dedicated pin. Stay on the TTL toggle. Analog mode maps 0-5 V onto
  laser power.
- Flash only sketches that `stim_compiler` generates. A sketch without the
  `stim_safe_pins` boot guard, such as a stock trigger sketch, leaves the laser
  pin floating at every reset.

## Network

- Never trust a written camera-to-port mapping. Derive it with
  `uv run probe_network.py`, which reads it off the wire. `probe_network.py
  --sweep` goes through the profile's backend (`set_packet_size`,
  `device_address`) and touches no vendor node itself.
- A resend is not a lost frame: two segments with about 9,700 and 3 resend
  requests over 20 minutes delivered identical frame counts. Resends turn into
  lost frames only when the grab loop is too slow to drain the pool.
- The resend asymmetry follows the switch, not the NIC port. Do not
  re-investigate the host side of the network on the strength of old notes.
- Basler: `gige_driver: socket` (user space, reliable resends). The in-kernel
  `filter` driver drops a frame on a lost packet with default resend settings
  (about 23% loss at 6 x 100 fps).
- Read RSS from an elevated shell. Unelevated, `Get-NetAdapterRss` returns a
  queue count and processor range nobody configured, with `MaxProcessors` and
  `RssProcessorArray` blank, and `configure_nic.ps1 -Check` refuses its RSS
  verdict.

## CPU placement

- Pin each grab thread to its own P-core (`pin_capture_threads`). A grab thread
  on an E-core runs a few percent slow, which the grab loop's per-frame budget
  cannot absorb.
- On a CPU with hyperthreading, `cpu_affinity.capture_core_pool` lists one
  logical CPU of every P-core before any core's second, by the CoreIndex
  Windows reports. Two grab threads then share a physical core only when the
  cameras outnumber the pool's physical cores. The reference rig has no
  hyperthreading, so its pool stays in logical order.
- Keep capture threads off the cores that carry NIC DPC
  (`capture_core_exclude`). A grab thread there is descheduled by the traffic it
  is receiving. `capture_core_exclude` is `[0, 1]` on the reference rig, where
  those cores spend about half their time in NIC DPC.
- Do not confine RSS or encoders to a core subset. Confining RSS to the E-cores,
  pinning encoders to the P-cores and one encoder per E-core each measured worse
  (HISTORY.md). The defaults of `configure_nic.ps1` restore the vendor RSS
  placement. Pass other values only for a one-variable experiment.

## Multi-process capture (stage 1, experimental)

- `capture_processes` above 0 selects `ProcessCameraManager`
  (`rig_setup.make_manager`), which captures the cameras in worker processes.
  The GUI opens no camera for such a profile
  (`MainWindow._capture_processes_refusal`). Only the local-only `probe_mp.py`
  builds one. `session_metadata.json` records the request (`capture_processes`)
  and what ran (`capture_processes_used`).
- `gui_app/mp` refuses a CPU other than x86-64, because its shared-memory
  protocol relies on aligned 8-byte loads and stores. Cross-process int64 fields
  go through aligned numpy views, never `struct`.
- The ledger (`gui_app/mp/ledger.py`) publishes in a fixed order: presence
  before the frontier, bits before `decided_upto`, `retired_at` before
  `retired`, the final announce before `eos`. A worker harvests at least every
  `ring_bits / fps` seconds, on its grab loop's timeouts too.
- Only the parent deletes `blockids.partial`, and only once it holds that
  worker's stop results. A worker that misses the stop's results bound is
  terminated. Capture workers opt out of Windows' EcoQoS throttling.

## Measurement discipline

- Never time a GIL-releasing call with a wall clock. numpy releases the GIL for
  a copy and re-acquires it before returning, so the wait for the GIL lands
  inside the bracket: a 0.08 ms copy reads as 2.7 ms. Separate executing from
  waiting with `QueryThreadCycleTime` (the local-only
  `tools/experiments/probe_gil_wait.py`). The budget is 300 µs or less of
  GIL-held work per thread per frame, which is safe at 17 threads. About 1000 µs
  breaks the 10 ms budget at 11 threads.
- Never measure with a second Panopticon running. Two instances contend for the
  GIL, the NVENC session cap and the cameras, and produce false divergence.
  `probe_guard` refuses to start beside another instance, and `gui.py`'s
  single-instance check calls `probe_guard.other_panopticons()`, so both use the
  same matching rule.
- The local-only `probe_lag.py` starts the board only after every camera is
  armed and exits 4 otherwise. `--no-ready-barrier` exists only to compare with
  runs recorded before the barrier.
- Run no suite, analysis or second probe beside a rig measurement. Their CPU
  load changes the numbers, and their child processes make a guarded probe
  refuse.
- After an interrupted command that started a probe or the GUI, list the Python
  processes and stop what it started. A leftover process keeps the cameras and
  the serial port.
