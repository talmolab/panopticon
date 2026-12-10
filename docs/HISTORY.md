# Project history

This is the engineering ledger: dated decisions, measurements and dead ends that
explain why the code and the profiles hold the values they do. The code states
each rule in the present tense and does not retell the story behind it. The
story is here.

Each entry is one bullet: the date, what changed or what was measured, and the
number that decided it. From 2026-09-15 on, an entry names the commit it
landed in, in backticks, and a measurement that changed no code says so. A
section that closed dead ends lists them at its end, so nobody runs them
again, and the last section indexes them all.

Live measurements and the current performance picture are in
[docs/INTERNALS.md](INTERNALS.md). This file is the chronology.

---

## 1. Calibration coverage HUD (May 2026)

- 2026-05-28: A full-video sleap-anipose solve of all cameras reached 0.37 px
  reprojection error on this rig (0.063 px on the other). The GUI's Solve and
  `1_calibrate.py` fit a subsample and degrade the result, so solve from full
  videos.
- 2026-05-29: Coverage HUD merged and validated on the rig: a live ChArUco
  coverage graph in the sidebar, 30 fps calibration capture and preview,
  parallel NVENC encode, a snapshot button. READY is a connected
  co-visibility graph, not all 15 pairs, because the board is one-sided and
  opposed cameras can never co-detect. The design rationale (READY conditions,
  marker versus corner counting, reprojection targets) moved into
  `docs/INTERNALS.md`, and the old `CALIBRATION_HUD_HANDOFF.md` was retired.

---

## 2. Capture pipeline stabilisation (June 2026)

- 2026-06-10: cam6 stream stall. A GigE stall freezes the grab loop and its
  frontier, so the coordinator force-drops every later trigger. Restarting the
  grab is the only recovery short of restarting the GUI.
- 2026-06-12: Inline encode removed from the grab loop. Encoding on the
  critical path broke the 10 ms per-frame budget under six-thread contention
  and dropped about 28% of frames.
- 2026-06-12: `gige_driver: socket` adopted. The in-kernel `filter` driver with
  default resend settings discards a frame on a lost packet instead of asking
  again: about 23% loss at 6 x 100 fps.
- 2026-06-12: Legacy ChArUco layout diagnosed. The physical board predates
  OpenCV 4.6, so the OpenCV 4.7 `CharucoDetector` finds 0 corners and reports
  nothing wrong without `setLegacyPattern(True)` (`board_legacy: true`).
- 2026-06-17: `kick_max_lag: 1000` starved capture (24% loss). The NV12 ring
  scales with the cap, and 1000 was too much memory pressure.

Dead ends, do not retry:
- A bigger `kick_max_lag` ring (1000 starved capture, 24% loss).

---

## 3. Optostim and laser safety (July 2026)

- 2026-07-24: `-g <fps>` (one IDR per second) and `-movflags +faststart` set on
  every mp4 writer. Without them one 898 s, 415 MB recording held a single IDR,
  could not be sought in LUC3D, and `ffprobe` could not walk it in 10 minutes.
- 2026-07-26: Stimulation node editor added. The stim board is the camera
  trigger board (one Arduino Mega on COM3), so the generated sketch does both
  jobs.
- 2026-07-26: Suppressing the DTR reset (`dtr=False`, `rts=False` before
  `open()`) tried. It removed the boot flash, but the board then ignored the
  config and emitted zero triggers (`Total_Packet_Count 0` on all six). The
  reset returns the sketch to `setup()` with a cleared receive buffer, and the
  start depends on it. Dead end.
- 2026-07-27: The laser flash in the reset window resolved by one long-lived
  serial connection plus an `RDY <n_cams> <fps>` ack. The reset moves to launch
  and Apply, never Record.
- 2026-07-27: OpenCV floor raised to 4.7. OpenCV 4.6 crashed on the
  `chessboardCorners` accessor and turned the `setLegacyPattern` guard into a
  no-op without a message.
- 2026-07-27: A 44-minute run lost 6.34% (a 23-minute run the same day lost
  43%). The cameras split into two network groups, one segment with about
  460,000 resend requests against about 313 for the other, and the worst camera
  rode `max_lag`.
- 2026-07-27: A 6.8 kΩ pulldown on the laser MOD line measured ineffective. The
  CNI PSU-III's MOD input has an internal pullup far stiffer than 6.8 kΩ, and a
  resistor low enough to beat it would exceed the Arduino's 20 mA per-pin limit.
  The hardware fix was abandoned, and the long-lived connection solved the flash
  instead. Dead end.
- 2026-07-27: Stall recovery and `retire()`. `grab_thread` re-arms after 25
  consecutive timeouts, up to 5 times. `_resync_offset()` recovers the true
  ordinal from the device timestamp and refuses when the gap is not within 0.25
  of a period. `retire()` drops a camera that cannot realign, so the survivors
  keep recording aligned. cam6 had stalled on 2026-06-10, cam1 on 2026-07-27.

Dead ends, do not retry:
- `dtr=False` or `rts=False` to suppress the reset (zero triggers).
- A pulldown on the PSU-III MOD line (the internal pullup is too stiff, so use
  the interlock).

---

## 4. Exposure, limiter and the 240/480 A/B (August 2026)

- 2026-08-11: Recording exposure and gain raised from 2000 µs and 0 dB to
  3000 µs and 6 dB (about 3x). The old pair put 65% of pixels in levels 0-15,
  with 21.5% clipped at 0, destroyed at the ADC. Modelled, about 7x total would
  clip 12.7%. Prefer IR illumination, then exposure, then gain.
- 2026-08-11: `trigger_rate_limit: 0` tried and reverted the same day. It
  removes the exposure floor but costs 8-15% of frames in transmission, because
  every camera bursts onto its link at once after the shared trigger. Delivery
  was 85-92% against 99.98%, and the released rate fell from 87.7 to 76.9 fps.
  Dead end.
- 2026-08-11: `kick_max_lag` A/B over 100,968 frames (17 minutes, identical
  camera settings). At 240 the rig lost 12.34% and released 87.68 fps. At 480 it
  lost 0.88% and released 99.14 fps. 480 adopted on 3dpose. The laggard drifts
  to whatever the cap is, so raising it further buys little.
- 2026-08-11: The rotating laggard traced across sessions: cam1 (07-27), cam5
  (08-11 13:55), then cam2 (08-11 14:32). cam5 and cam2 are in the light-resend
  group, so the July hypothesis blaming packet loss on cams 1, 4 and 6 was
  retracted: resends were not the mechanism.
- 2026-08-11: NVENC lazy-import deadlock. The whole process wedged with one
  thread parked in `importlib.find_spec()` under `Encode()`. The import is now
  warmed once, single-threaded, inside the load lock.
- 2026-08-11: Double-start state bug: a second acquisition left the cameras
  streaming while `_state` read IDLE.

Dead ends, do not retry:
- `trigger_rate_limit: 0` (8-15% loss in transmission).

---

## 5. First cause and the backend split (early September 2026)

- 2026-09-03: First cause of the rotating laggard found. `img = result.Array` in
  the grab loop is a GIL-held 2.3 MB memcpy (0.837 ms per frame per camera)
  against a 10 ms budget every grab thread shares. Whichever thread lost the GIL
  lottery became the laggard. `GetArrayZeroCopy` costs 0.157 ms (5.33x less).
  Rig result at six cameras: cycle 12.0 down to 10.00 ms, avg_proc 5.2-5.5 down
  to 0.79-0.84 ms, and underruns 245-882 down to 0. Cross-camera lag went from a
  median of 235-479 to median 0, p95 1, max 2, and forced drops from 12.34% to
  0%. `np.frombuffer(GetBuffer())` measured 0.902 ms, no better than `.Array`.
  The laggard came back at nine cameras (section 6), and section 8 finds its
  main cause.
- 2026-09-03: GIL-wait budget measured with `QueryThreadCycleTime`, not a
  wall-clock bracket. Up to 300 µs of GIL-held work per thread per frame is safe
  even at 17 threads, and about 1000 µs breaks the 10 ms budget at 11. This is
  the acceptance criterion for any hot-path change. A wall-clock timer around a
  GIL-releasing call reports the re-acquisition wait as work (a 0.08 ms copy
  read as 2.7 ms), the mistake that misled the project twice.
- 2026-09-03: Transport CPU measured. Both camera ports report
  `NumberOfReceiveQueues = 1`, so each port's 78,000 packets per second go
  through one core's DPC (about 46% on cores 0 and 1 at six cameras). Resend
  count is not loss: the discards are recovered.
- 2026-09-03: Physical network triage cancelled. After the zero-copy fix a 60 s
  six-camera run had `Failed_Buffer_Count = 0` on all six at 100.00% capture.
  Resends were never the binding constraint. A grab loop too slow to drain the
  pool was.
- 2026-09-03: 20-minute validation: 120,106 frames identical on all six, 99.95%
  kept, crossing the 16-bit block-ID wrap without incident. RSS at 4 queues
  applied but changed nothing measurable (DPC still about 46% on cores 0 and 1),
  so it is not the lever.
- 2026-09-03: The pypylon cold path moved to `gui_app/backends/basler.py`
  behind the `CameraBackend` and `GrabResultProtocol` contracts. The per-frame
  grab result is not wrapped, because a wrapper that built the array would
  bring back the GIL-held copy.
- 2026-09-03: The PEP 723 header left `1_calibrate.py`. The solve runs in the
  project environment and works offline, and the `opencv-contrib-python>=4.7`
  floor moved to `pyproject.toml` with it.
- 2026-09-03: Two sketches held and swapped automatically per acquisition type.
  Calibration always gets the recording-only sketch, so a calibration can never
  activate stim.
- 2026-09-03: `apply_exposure_gain()` runs at every acquisition start
  (`calibration_exposure_us` and `calibration_gain_db` profile fields) and
  clamps to the exposure ceiling, so a calibration exposure cannot leak into a
  recording.
- 2026-09-03: Padding check corrected in a second review round.
  `result.PaddingX` and `PaddingY`, the grab-result fields, are always present
  and checked on every frame. The earlier text had confused them with
  `cam.PaddingX`, the nodemap feature, which this model does not have.
- 2026-09-04: Block-ID rate check added (`frame_sync.check_block_id_rate()`),
  called from `sync_encode.stop()` and `align_recording()`.
  `BLOCK_RATE_TOL = 0.003` is measured across 74 camera-sessions (+220 to
  +250 ppm of the configured rate). 1% was rejected because it lands on the
  1-in-100 partial skip, the case the check exists to catch.

Dead ends, do not retry:
- Bracketing a GIL-releasing call with a wall-clock timer (it measures the wait
  as work).
- Physical network triage on the strength of resend counts (resends are
  recovered).

---

## 6. Nine cameras (10-14 September 2026)

- 2026-09-10: Third switch and subnet added (192.168.5.0/24 on Ethernet 3),
  cameras 7-9 installed, `n_cameras` 6 to 9. New serials must sort after the
  existing ones, or every later camera is renamed and old calibrations attach
  to the wrong hardware.
- 2026-09-10: `max_num_buffer` 1000, then 250, then 600 in one day. The
  nine-camera RAM preflight refused 1000 (19.3 GiB of pool), and 250 was raised
  to 600 after cam9 held 2.4 s of delivery lag for a whole recording. The value
  became a profile field, so the preflight's advice can be followed. The pool
  must be at least `kick_max_lag`.
- 2026-09-10: `kick_max_lag` 480, then 240, then 480 in one day. At 240, cam9
  sat 240 frames (2.4 s) behind, and 4,682 triggers that all nine cameras
  captured were force-dropped.
- 2026-09-10: A nine-camera calibration solved only 4 cameras while every
  per-camera figure (`paired 260/250`, `grid 4/3`) read satisfied. The
  co-visibility graph was three separate components, and the solve keeps the
  largest. Two groups sat at 46 shared detections. They would have merged at
  `min_edge` 40 but not at 80.
- 2026-09-10: HUD thresholds `min_per_cam_shared` and `min_edge` from 250 and
  80 to 120 and 40. 250 and 80 were about 4x and 2.7x the solver's caps, which
  made a nine-camera calibration take far longer than the data could be used
  for.
- 2026-09-10: `probe_network.py` located cam5 and cam6 in ten seconds after they
  had been plugged into each other's switches. The camera-to-port mapping
  changes, so never trust a written one. Derive it off the wire.
- 2026-09-10: Camera temperatures recorded in session metadata for the first
  time. Temperature did not order the laggards: the hottest camera (cam6,
  75 C) had the least lag.
- 2026-09-10: NVENC session-release race documented (only the destructor frees
  a session). An explicit pop-and-delete plus `gc.collect()` proved
  insufficient (see 09-14).
- 2026-09-10: The laggard's `Release()` noted at 3-4 ms against about 1 ms on
  healthy cameras. The GIL cost of `Release()` was unmeasured and parked.
- 2026-09-11: Switch flow control set to symmetric. Resends on the switch with
  flow control disabled fell from 16,800 to about 10 per 90 s.
- 2026-09-11: The two original switches swapped between NIC ports. The noisy
  group followed the switch (about 11,000 resends either side), so the
  asymmetry is the switch, not the NIC port or its interrupt placement. Do not
  investigate the host side again on the old notes.
- 2026-09-11: First CPU-placement work (affinity, thread priority, timer
  resolution). Every earlier optimisation had attacked the GIL or the network
  only.
- 2026-09-11: Nine-camera DPC sample: cores 0 and 1 (P-cores) at 55-56%, core 2
  (an E-core) at 66%, the rest under 3%. RSS queue count 1 to 4 changed nothing
  measurable.
- 2026-09-11: `pin_capture_threads` enabled. A grab thread on an E-core runs a
  few percent slow. Two grab threads on one core carrying NIC DPC gave one
  camera a monotonic lag (67 to 173 frames) with zero underruns: pure CPU
  contention.
- 2026-09-11: Thread-placement flags moved into the shared `rig_setup` path.
  The GUI had run unpinned while every probe read as pinned, because the
  preview grab threads pin as they start and a flag applied after `open_all`
  reached only the recording threads.
- 2026-09-11: Live thermal watch added (`thermal_poll_s`). Four of nine cameras
  sat above the 76 C Critical threshold by installation over a 600 s run (cam6
  peaked at 80 C against an 81 C shutdown), so its warnings fired all the time.
  The 3dpose profile turned the watch off the same day (`thermal_poll_s: 0`),
  to come back once heatsinks cooled the cameras. Temperatures still went into
  session metadata.
- 2026-09-11: 3dface HUD thresholds pinned in its profile, so a change to the
  3dpose-tuned code defaults cannot lower that rig's bar without a measurement
  on its own cameras.
- 2026-09-14: `capture_core_exclude: [0, 1]` keeps grab threads off the NIC DPC
  cores (median, p95 and max lag 0, 6 and 12 there, against 0, 1 and 1
  excluded).
- 2026-09-14: Rings allocated before the triggers start. A camera whose ring was
  allocated late began 124 frames behind, rode `kick_max_lag` the whole session
  and force-dropped 2,036 frames.
- 2026-09-14: `calibration_min_edge` 40 to 20. Waving the board still demanded
  too many pairings. A 9 of 9 solve had succeeded at 40, so 20 keeps a margin.
  The per-pair HUD prompt was removed: it repainted every tick and named a pair
  the operator was often not working on.
- 2026-09-14: Stim guard added after a recording was 59.9% mislabelled.
  arduino-cli lost the serial-port race, Apply failed, and a recording went
  ahead labelled stimulated (1503 frames, 900 of them "stimulated") though
  nothing fired. Record is refused until an Apply succeeds.
- 2026-09-14: NVENC probe moved out of process. In-process, the session release
  always races the next allocation, and two 600 s GUI recordings hung against
  the 12-session cap.
- 2026-09-14: `probe_guard` added after three concurrent Panopticon instances
  (loop scripts that outlived their `pkill`) produced two false "divergence"
  findings that drove two code changes, both since reverted. It needs both a
  command-line scan and a lock file.
- 2026-09-14: `probe_seq.py` added. Three consecutive 600 s recordings in a
  fresh process pass, while a mixed in-process sequence (recording,
  calibration, recording) degrades the second recording (encode queue qsize
  183-204 of 200).

Unresolved at this point: one camera occasionally lags in a mixed in-process
sequence, and the GIL cost of `Release()` is unmeasured (parked). Section 8
finds the holder.

Dead ends, do not retry:
- Confining RSS to the E-cores (`-BaseProcessorNumber 2`): a regression.
- Pinning encoders to the P-core set (`encoder_pcores`): grab copy time rose
  from 0.7 to 2.8 ms, and divergence did not stop.
- Pinning each encoder to a single E-core: one E-core cannot sustain a
  1920 x 1200 stream at 100 fps (cam9 fell 321 frames behind).

---

## 7. The audit, the simulated rig and the public release (15-21 September 2026)

- 2026-09-17: The calibration solve keeps the largest connected group of
  cameras instead of the group holding cam1, records every quality figure, and
  exits with machine-readable error codes (`9184c1f`). The GUI launches it with
  `sys.executable`, so the solve no longer needs uv (`0ece45e`).
- 2026-09-17: Every rung of the NVENC keyword ladder keeps an explicit GOP, and
  an exhausted ladder raises (`19e03be`).
- 2026-09-18: The GOP never reached NVENC. The ladder passed `gopLength` and
  `idrPeriod`, which PyNvVideoCodec ignores, so every mp4 held one keyframe
  (27,114 frames, 1 IDR) and seeking decoded from the start of the file. The
  keys are lowercase `gop` and `idrperiod`, and the launch preflight counts IDRs
  with `nvenc.gop_is_honoured()` (`a6f489e`). The offline test had asserted the
  wrong names, so it enforced the bug. Recordings made before keep their single
  keyframe.
- 2026-09-18: A simulated camera backend and trigger board with fault injection
  (`42828da`), and a suite that drives the whole window on it with pypylon
  unimportable (`732f199`). The window then loads the camera backend only after
  the profile has named it, so Panopticon starts on a host without the vendor
  SDK (`5c144f0`).
- 2026-09-18: libx264 CPU encoder behind the encoder factory (`813246e`). A host
  with no usable NVENC had only `raw.bin`, about 129 GiB per camera per 10
  minutes at 1920 x 1200 and 100 fps. The launch hardware check runs the NVENC
  session probe, the libx264 bench and the encoder selection off the UI thread
  (`160aaa9`, `7c5a984`).
- 2026-09-18: Cameras are named by the profile's `camera_serials`: cam(i+1) is
  entry i, an unlisted device is ignored, and a listed serial that did not
  enumerate is refused by name (`e1b7963`). The profile's
  `gev_bandwidth_reserve_pct` and `gev_bandwidth_reserve_accum` reach each
  camera at open, and nothing sets them by default (`097e5bd`, `e1b7963`).
- 2026-09-18: The sidebar prefills experimenter, assay, cohort, cage and notes
  from the profile's `metadata_defaults` instead of one operator's values. A
  date the operator did not type refreshes when it is read, so a GUI left open
  past midnight files the session under the right day (`b80f79c`).
- 2026-09-18: The legacy campy acquisition path and its submodule removed,
  because nothing imported them (`71a10db`). The package metadata declares the
  license, and the vendor SDKs moved into a dependency group (`d81564b`).
- 2026-09-18: The trigger sketch prints an 8-hex sketch identity in its RDY ack,
  so the host compares what the board runs with what it wants (`8fc65eb`). A
  stop is confirmed by `RDY n 0` on RDY firmware (`4a43133`).
- 2026-09-18: The test suites had been rewriting the operator's remembered
  profile. `QSettings.setDefaultFormat` plus `setPath` does not redirect a
  two-argument `QSettings(ORG, APP)`, so the next launch would have opened the
  simulated rig. `PANOPTICON_SETTINGS_FILE` now redirects the store (`486cbc9`).
- 2026-09-19: First rig session of the audited code, nine cameras, 20 s at
  100 fps. Every camera had one keyframe per second, and seek time was flat at
  55-87 ms against 2.5-9.0 s on an older file. Block IDs were identical on all
  nine, and forced was 0. cam6 alone degraded (lag 129, 244, then 278 of 480,
  with a 12.7 ms cycle) and was also the hottest camera (77.6 C, peak 80.6 C).
  Measured on the rig; no code change.
- 2026-09-19: Later the same day a 5-minute calibration and a 5-minute recording
  peaked at a lag of 1 of 480. cam6 was at the same temperature (77.8 C, peak
  79.7 C), so heat alone did not predict the laggard. Frame loss was per switch:
  the three cameras on one switch lost 12 buffers each and the other six none.
  Measured on the rig; no code change.
- 2026-09-20: GPL-3.0 license text added (`b10f992`). The repository was made
  public, with the audit branch as its first pull request.
- 2026-09-21: The overwrite prompt deletes the earlier session and records fresh
  under the same name, instead of moving it aside. Repeat takes had left
  `.previous-HHMMSS` folders to prune by hand. The prompt defaults to Cancel,
  and the delete runs after the serial port opens (`31fff80`).
- 2026-09-21: A kick-mode session no longer runs a post-hoc alignment re-encode
  by itself. It says when the videos are unequal and points at `2_align.py`.
  Heat is reported after a recording only when frames were lost (`52bae8d`).
- 2026-09-21: Calibration exposure 15 ms to 5 ms after the lighting was
  improved (`78721e0`). The same commit turned the live thermal watch back on
  (`thermal_poll_s` 0 to 20) before any heatsink, because it is the only alert
  that catches a hot camera before it shuts down. It had been off because it
  nagged. It stopped nagging once the report after a recording mentioned heat
  only when frames were lost (`52bae8d`).
- 2026-09-21: The new lighting heated the array. Seven of nine cameras sat above
  Critical, and six peaked at 81.0-81.1 C, the shutdown point, where a camera
  stops delivering. The fault rotated from cam4 to cam6 to cam5 across switches,
  and the coordinator force-dropped whole sessions (20,560 forced in one run).
  After a cool-down (camera power unplugged, lights off) the recording was
  clean: worst lag 54 of 480, forced 0. Measured on the rig; no code change.
- 2026-09-21: The audit merged into master (`302d943`). This ledger replaced the
  dated narrative in CLAUDE.md (`ade997b`). The public tree was slimmed: the
  test suites, dev probes, tools and doc generators became local-only and
  gitignored (`2cf12e1`).

---

## 8. The GIL holder found (22 September 2026)

- 2026-09-22: The first rig baseline was blocked on heat. At idle four cameras
  sat at 78.3-79.6 C, flat for ten minutes, and cam6's over-temperature error
  count read 3. The maintainer fitted heatsinks. After a cool-down all nine read
  34.5-35.4 C. Measured on the rig; no code change.
- 2026-09-22: The excursion caught live on the heatsinked array, in three
  150-165 s runs of the capture probe. It was a drift, not a gap: cam2, whose
  grab thread was pinned to CPU 11, fell 205, 367 and 367 frames behind (of
  480) at 10-13 frames per second, with forced 0. In 20 of 20 native py-spy
  dumps its grab thread was waiting to re-acquire the GIL. The GIL was held
  about 77% of wall time, and 87-90% of that by the encoder threads inside
  PyNvVideoCodec's `Encode()`, uploading each NV12 frame (`cuMemcpy2DAsync_v2`)
  without releasing the GIL. Of the capture cores, CPU 11 alone carried about
  13% interrupt and 5% DPC time. Measured on the rig; no code change.
- 2026-09-22: Heatsinked idle equilibrium at 15:33: 72.1-77.2 C and still
  creeping (cam6 77.2, cam4 76.7, cam5 76.2 C, all three at Critical). A
  recording adds 1-2 C. On the a2A1920-165g5m the Critical (76.0 C),
  over-temperature (81.0 C) and hysteresis (4 C) values are read-only firmware
  values. Measured on the rig; no code change.
- 2026-09-22: RSS false alarm. The rig check read all three camera ports at 4
  queues on processors 2-9, the setting section 6 records as a regression. The
  read was unelevated, and `Get-NetAdapterRss` without elevation reports values
  that are not the adapter's (with `MaxProcessors` and `RssProcessorArray`
  blank). Read elevated, the ports had been at 1 queue on processors 0-23
  throughout, so no baseline changed. `configure_nic.ps1 -Check` now refuses the
  RSS verdict when it is not elevated (`c0a1e39`).
- 2026-09-22: Temperature reads do not starve the grab threads. The check used
  39 archived nine-camera runs that read every camera's temperature every 5 s.
  In them the slowest camera fell below 90 fps in 1.4% of the intervals
  containing a read (n = 793), against 2.9% of the others (n = 3,211). Closed.
  No code change.
- 2026-09-22: The morning's "cam6 158 of 480" run was loss plus drift, not one
  slow camera. cam6 retrieved 8 frames in 1.4 s while every other camera
  retrieved about 145, and then skipped 88 block IDs within one second. cam2 to
  cam6 then drifted together for about 10 s. The run lost 2.15% of triggers,
  with forced 0. No code change.
- 2026-09-22: Simultaneity measured with an IR LED on the stim pin pulsed at
  2 Hz for 45 s: all 92 rising edges landed on the same trigger in all nine
  cameras. Measured on the rig; no code change.
- 2026-09-22: GIL-free upload prototype, on the GPU alone. It copies each frame
  into page-locked staging with numpy, which releases the GIL, and lets the
  driver DMA it. The GIL held per `Encode()` fell from 0.44-0.72 ms to about
  0.07-0.09 ms, and the encoders' GIL occupancy at 9 x 100 fps from about 42% to
  10-15%, with byte-identical bitstreams. A host synchronize of the encoder
  stream drained NVENC's pipeline and spun a core (2.7 ms of CPU per frame).
  Per-buffer CUDA events replaced it. No code change.
- 2026-09-22: Rig A/B of that prototype, seven 150 s runs, against the
  maintainer's bar (after the first 2 s no camera more than 5 frames behind, and
  forced 0). The production path passed 0 of 3 (worst 267, 155 and 45 frames)
  and had failed 6 of 6 runs that day. The pinned upload passed 2 of 3 (56, 5,
  5), kept every camera within 3 frames after 15 s in all four pinned runs, and
  forced was 0 in all seven. What remained were short events 4-12 s after the
  start that hit one switch's cameras together, alongside incomplete buffers or
  NIC DPC saturation on CPUs 0-2. Cost: about 0.8 more cores and 2.6 GiB more
  private memory. Measured on the rig; no code change.
- 2026-09-22: Page-locking the whole NV12 ring, instead of copying each frame
  into staging buffers, was the prototype's runner-up. It was the only variant
  that also lowered CPU, to 0.36-0.46 ms per frame against 0.88-1.03 ms for the
  production path. It pins 21.5 GiB at nine cameras, CUDA warns against
  page-locking that much, and it is safe only in kick mode. It was not run on
  the rig and stays open: a rig A/B is worth it if the staged upload's extra
  0.8 cores matters. No code change.
- 2026-09-22: Thermal policy. A fan is not an option on this rig, and the
  cameras' thresholds cannot be raised, so Panopticon's reaction changed. It
  warns at the camera's reported shutdown point minus `thermal_warn_margin_c`,
  and no longer on Critical alone (`86e18a7`, and the live watch in `f4ad2da`).
  The program default is 3.0 C. The 3dpose profile sets 2.0, so it warns at
  79 C. `BsliDeviceTemperatureOverwrite*` fakes the reading and defeats the
  camera's shutdown, so Panopticon never writes it.
- 2026-09-22: FLIR support is a `ctypes` binding to the Spinnaker C API
  (`224eccf`) with a simulated SDK behind the same methods (`71992c1`), not
  PySpin. The C calls release the GIL, give zero-copy frames and need no wheel.
  PySpin's GIL behaviour and copying are undocumented, and its Python 3.10 wheel
  is built for NumPy 1.x while Panopticon needs NumPy 2. Merged as `769bbd7`.
- 2026-09-22: Free-threaded CPython (3.14t) checked and set aside: only numpy
  ships cp314t wheels, and pypylon, PyNvVideoCodec, PyQt5 and OpenCV do not. No
  code change.

Dead ends, do not retry:
- A host synchronize of the encoder's CUDA stream per frame (it drains NVENC
  and spins a core).
- Writing `BsliDeviceTemperatureOverwrite*` to quiet the thermal alert (it
  defeats the camera's shutdown).
- A shorter `sys.setswitchinterval` against the encoders' GIL hold: a C call
  that holds the GIL cannot be preempted.
- Reading RSS from an unelevated shell (the values are not the adapter's).

---

## 9. The drop fix, FLIR and the review fixes (22-28 September 2026)

- 2026-09-22: Backend contract: optional members are read with `getattr`, and
  the Basler exposure-ceiling formula lives in the backend (`1ec1db0`). Each
  camera's timestamp tick rate is logged, with a warning when it is not 1 GHz
  (`8b5261f`). Merged as `31c830d`.
- 2026-09-22: Profile schema. The `camera:` block serves backends without a
  settings file, and FLIR refuses the Basler-only fields (`1b6e4f0`).
  `realtime_kick` defaults to true (`1b6c2d8`). An unknown backend, a quality
  outside 0-51 and a pool below `kick_max_lag` are refused at load (`16fef54`).
  Merged as `3839cc3`.
- 2026-09-22: Offline pipeline. A replace never cuts surviving cameras to a
  retired or short camera's length (`49c89bd`). The stim trace is rewritten
  whenever alignment replaces videos (`8663079`). A replace decodes every coded
  frame once and refuses on a count mismatch (`2f0f53c`). Merged as
  `c49545e`.
- 2026-09-22: App safety. Every exchange with the trigger board holds one lock,
  and a start does not retry after a quit (`8657083`). A start retry is refused
  once armed cameras counted triggers (`7b29419`), on pre-RDY firmware too
  (`527f47e`). The quit stands the board down even when the link reads as
  closed, and the port cannot be reopened afterwards (`a1f71f3`, `15ec781`). A
  second launch is refused before it touches hardware (`0867351`). Merged as
  `8da2802`.
- 2026-09-22: The GIL-free upload ported behind `nvenc.configure_upload`, host
  by default (`a30e89a`), with `pinned_upload_matches_host`, which stalls the
  encoder stream to prove the library copies on it (`ebc8f9c`). Merged as
  `a8ff8cf`.
- 2026-09-22: Capture core: kick-mode ring slots have an owner, so a backlogged
  frame is never overwritten (`a25c897`). A retirement's backlog is released at
  a pace the encoder queues can take (`f964746`), after rig logs from 09-21
  showed 2,221-2,227 queue-full drops (277-279 per surviving camera) blamed on a
  wedged encoder. A `stop()` that lands before `run()` is honoured (`172f6ea`).
  When it was ignored, it left a preview thread retrieving beside the recording
  thread. Failing grabs and dead starts retire the camera (`ceb4b7b`). Merged as
  `f3597c1`.
- 2026-09-22: Groundwork for multi-process capture: shared-memory primitives
  (`7068696`), a cross-process kick-out ledger (`06e8e86`) and a worker-side
  NV12 ring guard (`e68b89d`). Merged as `f4fcd7d`.
- 2026-09-23: Calibration hints and pairing use trigger ordinals, not frame
  indices (`9b2208f`). In a rig session with drops, 56% of near-coincident
  hints between two cameras were one frame apart, against 2-3% in sessions
  without drops. On a synthetic session with one missed trigger the affected
  pairs solved at 23.3 and 19.1 px, and at 0.17-0.19 px after the change.
  Merged as `5fee287`.
- 2026-09-23: The main window never starts the trigger board with an unarmed
  camera, and refuses a start when any camera took a frame before it
  (`59885f0`). Without that barrier, a camera armed 0.5 s late on the simulator
  recorded 49 trigger periods of offset with identical block IDs, which the rate
  check cannot see. The thermal alert follows the margin rule (`f4ad2da`).
  Merged as `799d2b6`.
- 2026-09-23: Multi-process capture, stage 1: capture worker processes behind a
  `CameraManager` facade, off by default (`0e79ff5`). Merged as `41e790d`. The
  GUI opens no camera for a profile with `capture_processes` above 0 until
  stage 2 (`8d11f4b`).
- 2026-09-23: External TTL trigger mode (`trigger_source: external`). The
  recording is refused when any camera receives a frame before every camera is
  armed (`4139318`). Merged as `fc61510`.
- 2026-09-23: A silence every camera shares is waited out for two stall windows
  (about 15 s), and then the cameras re-arm, because a stalled shared switch,
  NIC port or USB host needs the re-arm. The bound of two windows is a choice,
  not a measurement (`c295cf1`).
- 2026-09-23: Rig check of the merged pinned upload, eight 150 s runs over
  three arms. The GIL drift is gone (grab-thread `rel` 0.02-0.04 ms against
  0.44-1.12 ms on the host upload), but only 1 of 6 pinned runs met the bar. The
  failures were events grouped by switch segment: CPU 2 DPC at a median 62-66%
  with peaks of 76-104%, bursts of incomplete buffers, and about 2% of triggers
  lost on the wire in two runs. The host upload drifted cam6 to 480 frames (488
  forced). Shared and own CUDA contexts lagged alike, and own used 1.5-2.2 GiB
  more GPU memory. Measured on the rig; no code change. A network and interrupt
  investigation is next.
- 2026-09-23: The pinned upload with the shared context became the profile
  default (`d0f7bac`).
- 2026-09-23: NV12 ring leak. After one GUI recording the process kept about
  21.6 GiB, the nine cameras' rings, and the next Record was refused ("33.1 GiB
  needed, 18.1 GiB available"). The ring, the router's sink and the encoder's
  recycle hook formed a reference cycle that only a full collection frees, which
  a quiet GUI never runs. Each acquisition now frees its rings when it stops
  (`f8566ee`). Every probe run and suite had passed. Only the second Record in
  the real GUI showed it. In the maintainer's GUI session after the fix (two
  recordings and a calibration), memory went back to about 13 GiB after each
  stop, the worst lag was 1 frame and forced was 0.
- 2026-09-23: Calibration solve crash. `cv2.calibrateCamera` asserted in
  `initIntrinsicParams2D` on two partial views of cam2 whose corners lay on one
  board row, and ordinal hints find more partial views. Views that fit no
  homography are now skipped before the fit, and one camera's OpenCV error fails
  only that camera (`032e054`). The failing nine-camera session then solved with
  every pair graded good.
- 2026-09-23: cam6 got a second heatsink and idles about 2.5 C cooler. No code
  change.
- 2026-09-23: The FLIR backend merged (`46e7d82`). Five review rounds kept
  finding edge cases in the trigger witness, and round 5 let a dead narrow
  counter read as a clean witness past half its period (`7761615`). The rule
  became conservative: the witness never reports a clean camera from counts it
  cannot prove, and a counter narrower than `2**31` gives no count past half its
  period (`d3a3e64`, `2cf8690`).
- 2026-09-23: Camera-manager seam for other backends: `backend.open` receives
  the frame size and rate, and a backend's rate refusal refuses the start before
  any exposure is written (`144f568`). A pinned encoder counts itself closed
  only after its resources are freed, which removed a false teardown leak
  warning the rig check had printed (`66c875b`). Merged as `133c001`.
- 2026-09-23: Session logging, verbose for the volunteer phase at the
  maintainer's request, with the rule that logging must cost the acquisition
  nothing. Every line is stamped with milliseconds and its thread and written
  by one background thread from a bounded queue that drops and counts instead of
  blocking (`5aa3467`). `log_level` is normal, verbose or debug, default verbose
  (`405fdfa`). A session header, requested and read-back camera settings and a
  `session.log` in every session folder (`61d516b`). The 3dface `.pfs` gave 71
  false "(differs)" read-back lines per camera until only the writes the camera
  holds after the load were compared (`3df80ae`).
- 2026-09-23: The kick-out paragraph after a recording became one line with the
  effective frame rate (`61812bb`). The soft "RAM is tight" warning and its
  "Start anyway?" prompt were removed at the maintainer's request, and the hard
  RAM refusal stays (`ac5742f`).
- 2026-09-24: Logging merged (`e82e165`). `probe_flir.py`, the FLIR volunteer
  probe (`1489916`), and a `probe_network.py --sweep` that goes through the
  profile's backend (`08d046f`), merged as `bc99eaf`. The FLIR bring-up guide
  and issue template (`428eb97`).
- 2026-09-24: On a computer with no remembered profile, every launch opened
  3dface, reset COM3 and flashed 3dface's sketch, which holds no pin low at
  boot, until the operator chose a profile. Such a launch now opens no camera
  and no serial port and flashes nothing until the operator chooses, and
  `gui.py --profile NAME` opens and remembers a profile (`bf345be`).
- 2026-09-24: `rig_setup` applies the profile's `log_level`, so `probe_lag.py`
  (which `probe_mp.py` runs) and the capture workers log at it, and a
  normal-versus-verbose comparison measures something (`8d03136`).
- 2026-09-25: `probe_flir.py --pyspin` imported PySpin at the repository root,
  the one vendor import outside `gui_app/backends/`. The maintainer chose to
  move the stage's PySpin calls into `gui_app/backends/pyspin_probe.py`
  (`1f459c0`, merged as `b76b249`). The alternative was to exempt the probe
  from the vendor rule. CLAUDE.md now states the rule for every file
  (`1a13772`).
- 2026-09-25: The user docs were restructured so that each fact has one home.
  CONFIGURATION.md holds every profile field and the new-rig steps (`566edd2`).
  TROUBLESHOOTING.md holds the messages Panopticon prints (`0065eee`), and
  GLOSSARY.md the terms (`29f277a`). README keeps an eight-row table of the
  settings a new rig sets first and links CONFIGURATION.md for the rest. The
  laser alert has one wording, at the two points of action, INSTALLATION.md
  step 8 and WORKFLOW.md section 7 (`534a63e`). WORKFLOW.md and OVERVIEW.md
  (`2462bda`) and INTERNALS.md, SIMULATION.md and CPU_ENCODE.md (`3e01b43`)
  were rewritten for the merged code. A consistency pass then checked every
  page against the others (`8c71482`).
- 2026-09-25: The reference profile sets `camera_serials` to its nine serials.
  Before, it listed them only in a comment and named the cameras in
  serial-number order, so a camera that failed to enumerate renamed every camera
  after it. The list is in ascending order, which is the order the cameras were
  already named in, so existing calibrations keep their camera names
  (`e68d682`).
- 2026-09-25: The desktop shortcut opened a console window before
  Panopticon's. In a venv made by uv, `Scripts\pythonw.exe` is a copy of the
  console launcher and starts the console `python.exe`. `make_shortcut.ps1`
  now checks the launcher's PE subsystem and, for a console one, points the
  shortcut at CPython's windowless venv launcher, copied to
  `Scripts\panopticonw.exe` (`9a2a90c`).
- 2026-09-25: No dialog opens after an acquisition. Its problems go to
  `WARNINGS.txt`, the log and the status bar, at the maintainer's request: the
  dialog opened after most takes for one routine line, the effective frame
  rate (`9f0dc5f`).
- 2026-09-25: The sidebar can be dragged wider, from 260 px to 900 px, and
  the coverage graph grows with it, at the maintainer's request: a larger
  graph is easier to read during a calibration (`51d945d`).
- 2026-09-25: At the maintainer's request, the window remembers its state
  between launches and the sidebar collapses to a camera-only view. A profile
  can be added from any file, the assay and cohort fields are gone, and notes
  is three lines (`3b7d365`).
- 2026-09-25: A recording's folder is `<mouse1>_<mouse2>_recording` instead
  of `recording` (`4753a3c`). LUC3D matches the sessions uploaded together by
  folder name, and every recording had the same one. LUC3D also loads any
  `*skeleton*.json` at a session's root. A new profile field, `skeleton`,
  copies a skeleton file there as `skeleton.json`, and the reference profile
  names the 20-node mouse skeleton.
- 2026-09-25: READY can also require the co-detection graph's algebraic
  connectivity, 30 on the reference rig (`4753a3c`). It was measured on the
  saved `codet_frames.json` files of 2026-09-21, 2026-09-23 and 2026-09-25,
  with pairs of 20 co-detections as edges. The per-camera counts and the
  one-group test passed at 220, 259 and 122 s, at a connectivity of 104, 60
  and 8.7. Connectivity reached 30 at 67, 234 and 130 s, and ended the takes
  at 125.1, 61.3 and 337.0. So 30 holds back only the weakly joined 2026-09-25
  graph, by 8 s. The weakest cut was always cams 1, 4, 7 and 9 against the
  other five. The display names the two sides of the weakest cut while the
  connectivity is short.
- 2026-09-25: READY can also apply per-camera view tests after the sample
  measures of ROS `camera_calibration` (`4753a3c`). They are the cells of a
  4 x 4 grid that the marker corners reach, the board's size in view and its
  tilt. They count co-detection ticks only and are off at 0. The coverage at
  every stop goes to the log, to set them from. The sidebar's Flat final
  second box, remembered per profile, records a floor request in the
  calibration's metadata. The HUD ran at 4.0 to 4.6 ticks a second on every
  calibration from 2026-09-21 to 2026-09-25. The docs said 10 to 20, and now
  say 4 to 5.
- 2026-09-25: The 345 s calibration of 2026-09-25 fitted cam5's lens to fx 748
  at 7.6 px and cam9's to 4125, each from about 487 detections. The lens gives
  about 1300, and six pairs were poor. Farthest-point sampling picks each
  camera's 60 views, and it picks the least typical views first, which in a
  long take are misdetections and pose flips. The solve now judges the views
  against a reference fit before the pick and leaves out those beyond 3 times
  the median view's error (`4d8468b`). The reference is whichever of two first
  fits reprojects the median view closer: one on 120 spread views, one on the
  old pick. Over the 27 cameras of the 2026-09-21, 2026-09-23 and 2026-09-25
  takes, the spread fit was dragged off on three (fx 6234, 1824 and 1988) and
  the pick on two. The other fit reprojected the median view closer each time.
  Re-solved from copies, 2026-09-25 went from a median pair RMS of 0.95 px
  with six poor pairs to 0.63 px with all 21 good, and 2026-09-23 stayed at
  0.74 px. On 2026-09-21 every tree link stayed good, but cam1-cam4 and
  cam1-cam9, off the tree on 13 and 9 shared views, turned poor. cam1's focal
  length there is barely observable (60-view subsets fit it anywhere from 1205
  to 3365). A 2% change in it moves those two stereo fits to basins 41 and 75
  degrees apart, so the old rule's clean pairs there were luck.
- 2026-09-25: The re-solve passed its acceptance checks only in part
  (`4d8468b`). On 2026-09-21, cam1, cam6 and cam9 moved 2.2 to 2.4% from
  their old focal lengths, against a 2% limit. Their new values lie within
  the spread of random 60-view fits, and closer than the old ones to a
  240-view fit. The old picks held misdetections at 88 and 376 px. cam4 moved
  the other way, to 1404, where the 240-view fit gives 1424 and the old fit
  gave 1429. On 2026-09-25, four cameras sat more than 5% from the median
  focal length. The good 2026-09-23 solve fails that test on four cameras
  too, because the lenses differ. Against its own 2026-09-23 fit, every
  camera but cam1 is within 2.3%. cam1's weakly determined fit gave 1232
  against 1411, as the old rule did (1229).
- 2026-09-25: A multi-view check finds what the pair RMS hides (no code
  change). Each corner seen by three or more cameras was triangulated from
  the others and reprojected into the one left out. From the old
  calibration.toml to the new one, the median error went from 5.9 to 3.2 px on
  2026-09-25 and from 3.1 to 2.4 px on 2026-09-21. On 2026-09-23 it rose from
  1.0 to 2.1 px, and on 2026-09-21 cams 1, 4, 7 and 9 rose while the top
  cameras fell. Most of the 2026-09-23 rise is the tree. cam2 now hangs from
  cam8 instead of cam3, on pair errors that both round to 0.78 px, and the
  old lens fits chained along the new tree give 1.8 px. Along either tree,
  the new lens fits were worse than the old on both good takes. Fitting each
  lens on every view within the cut, not on the 60-view pick, gave 1.0 px on
  2026-09-23 and 1.6 px on 2026-09-21. Each such fit took about a minute with
  LU. The batch was not merged into master, for the maintainer to decide.
- 2026-09-25: A first fit on 120 views made each camera's lens fit about 7
  times slower, 64 s against 9 s on 700 synthetic views. OpenCV's default SVD
  solve grows with the cube of the view count. The first fits solve with
  `CALIB_USE_LU`. On the 2026-09-25 take the spread fit with LU left out the
  same views as with SVD, and the camera sections of calibration.toml matched
  to the last digit. The nine-camera re-solves took 68 to 90 s each
  (`4d8468b`). On 700 synthetic views, 59 of them scrambled, a first fit on
  120 took 2.2 s with LU against 111 s with SVD. Both left out every
  scrambled view, 105 views in all with LU and 106 with SVD.
- 2026-09-25: The report names every camera it cannot vouch for, as
  `poorly_placed`, and the worker's summary opens with them. A lens fit above
  1.5 px or a focal length more than 1.6 times off the other cameras' median
  counts, and so does the smaller side of each poor tree edge. A solve can
  read every camera solved with one of them placed through a poor link, and
  a pair warning reads the same either way (`4d8468b`).
- 2026-09-25: Flat final second, a sidebar box (`4753a3c`), asks the solve to
  put Z = 0 on the board lying still at the end of the take (`4d8468b`). Z
  points towards the cameras, so LUC3D's floor grid lies on the arena floor.
  On a synthetic take every camera lands within 0.4 mm of its true height
  above the board. None of the three reference takes was recorded with it, so
  copies of them were re-solved with it set. 2026-09-25 happened to end with
  the board lying still in view of the five cameras above the floor. The
  floor came from cam5, with the cameras 2.0 degrees and 4.8 mm apart, just
  past the 2 degree warning. The lying board's corners, triangulated in the
  new frame, sit at Z = 0.9 mm with a standard deviation of 0.5 mm, 14.97 mm
  apart on the 15 mm board. 2026-09-21 and 2026-09-23 did not end on a lying
  board, and skipped the step with a warning.
- 2026-09-25: The floor step's open issues, from the 2026-09-25 tail (no code
  change). The floor frame comes from the camera with the lowest PnP error.
  That was the square-on cam5, whose tilt is the least determined: 0.3 px of
  noise moves its normal by 0.46 degrees RMS, against 0.09 to 0.14 for the
  oblique cameras. Its normal is 0.80 degrees off the plane through the
  triangulated corners. Fitting the board to the corners triangulated from
  every camera that saw it (Umeyama 1991) would level the floor by 0.8
  degrees. The worst
  camera, cam2, would then sit 1.36 degrees off, under the warning. Part of
  the spread is real: cam2 hangs from the bottom camera cam4 in the tree, and
  its chained pose disagrees with its direct pairs to the top cameras by 0.85
  to 1.22 degrees. The Z-up vote over every camera centre is fragile with five
  cameras above the floor and four below. Without two of the top cameras, Z
  would point away from the cameras that saw the board. Pointing Z towards the
  cameras that posed the board would hold, since a one-sided board is detected
  only from its front. The skip message names only the first three cameras,
  which on 2026-09-21 hid cam8's partial board.
- 2026-09-25: The reference profile sets the view tests to 7 fill cells, a
  board size of 0.10 and a tilt of 40 degrees (`07602ec`). A replay of the
  2026-09-21, 2026-09-23 and 2026-09-25 calibrations through the detector, at
  three tick phases each, passed every camera, and READY came no later. cam1,
  the far camera, binds on 2026-09-23 with 8 cells, a fifth-best size of 0.119
  and a fifth-best tilt of 44.2. One step stricter (8, 0.12 and 45) never
  reaches READY there. cam1 reaches 40 degrees only on views of 5 to 10
  markers, whose corner noise adds tilt. With a minimum marker count, its tilt
  value would drop to about 30. The tests miss the poor 2026-09-25 take. Its
  board lay still for the first minute, and 40-51% of five cameras' views
  repeat the view before. A test that skips repeated views would catch it.
  2026-09-23 itself only just reaches READY: cam1 ends with 112 to 121 paired
  ticks against 120, by tick phase. In the replay 2026-09-25 never reaches
  READY, because cam3 never has the board in more than 2 of its 4 grid cells.
  Each of the 27 videos decoded to as many frames as its `blockids.npy` holds,
  with block IDs running from 1 with no gap. WORKFLOW.md's coverage figures
  now come from the 2026-09-23 take.
- 2026-09-26: The final lens fit takes up to 120 views spread through the
  take from those within the cut, not the 60-view farthest-point pick
  (`2cebb39`). It solves with LU from two starts, the reference fit and
  OpenCV's own guess. It keeps whichever reprojects the median view closer.
  A fit on every view within the cut took 13.4 minutes on the 724 views of
  2026-09-25's cam2, so the sample is bounded. From OpenCV's guess alone, a
  120-view spread put 2026-09-23's cam4 at 1824 against 1424. From the
  reference alone, a test take's fit fell to 22. The median leave-one-out
  error went from 3.07 to 1.85 px on 2026-09-21, 1.01 to 0.82 px on
  2026-09-23 and 5.88 to 1.65 px on 2026-09-25. On 2026-09-25 the error of
  triangulated board distances fell from 1.01 to 0.084 mm. On 2026-09-23 every
  camera is within about 0.1 px of the old solve or better. On 2026-09-21 cams
  4, 7 and 9 stay worse, at 6.5, 6.8 and 3.0 px against 2.6, 2.8 and 1.4 px.
  All three sit on the weak side of the rig's cut, where cam1 sees the board
  small and far. A 240-view spread scored within 0.1 px of 120 on every take
  and took about five times as long. The floor found on 2026-09-25's tail
  now has normals within 0.48 deg and origins within 2.4 mm, against 2.0 deg
  and 4.8 mm before. The new calibration.toml of 2026-09-25 and of 2026-09-23
  went into every recording of its day, with the old files kept aside. With
  these results the batch merged into master.
- 2026-09-28: The trigger board's type is a profile setting, `board_fqbn`,
  with its highest pin in `board_max_pin` (`03d837d`). The maintainer allowed
  the code to keep calling the board teensy, provided it works with most
  stimulation boards and the docs give a schematic. Every compile, upload and
  pin check reads the two fields, in both main-window flashes and in the
  stimulation editor. Their defaults are the Mega 2560's, the only board
  tested, so a profile that sets neither behaves as before. The pin default
  stays 69 and not 53, because pins 54 to 69 are the Mega's A0 to A15 and 53
  would refuse them. The loader refuses a ceiling above 255, since the sketch
  stores a pin number in 8 bits.
- 2026-09-28: The pages follow three decisions of the maintainer (`03d837d`).
  Panopticon's responsibility ends at the trigger board's TTL outputs, so no
  page gives a laser procedure: no switch-off steps, power supply, interlock
  or beam block. One alert, the same on INSTALLATION.md step 8 and WORKFLOW.md
  section 7, says whose the device is and that every pin floats at a reset.
  It also says what `stim_safe_pins` holds low, and that a paradigm reaches
  the board only through Apply. INSTALLATION.md assumes the rig is cabled and
  wired, and drops connector pinouts, wire colours and switch menus. It gains
  a list of what a trigger board needs and a wiring schematic. The Display
  sliders' groove turned grey, so a moved slider reads at a glance, and the
  Display screenshot was retaken.
- 2026-09-28: A novice read-through of INSTALLATION.md, WORKFLOW.md and
  OVERVIEW.md reported 4 blockers and 16 confusing passages (`03d837d`). The
  pages now define a floating pin, say how to make the pin list and give a
  row for a wired rig new to Panopticon. They say what each
  `configure_nic.ps1 -Check` warning needs, how to end a take for the floor
  step, and that Test drives the pin for real. Requests outside the decisions were left out: switch-off
  steps for a device, the switches' addresses and a photo of the reference
  board. Renaming the solve's `CALIBRATING...` label would be a code change,
  so OVERVIEW.md points out its three dots instead.
- 2026-09-28: The NVENC launch check no longer fails a sound library when a
  stall ends early (`e2ee22a`). On a relaunch during the docs capture, one of
  15 stalls ended before its rewrite, the bitstream differed, and the check
  blamed PyNvVideoCodec. That session recorded with the host upload. The
  check now asks first whether every stall held, and repeats with a stall 4
  times longer, up to 3 attempts. Under three GIL-holding threads, 20 of 20
  checks needed the retry and all 20 passed. Under twelve, even 320 ms stalls
  ended early and the check chose the host upload, as it should.
- 2026-09-28: The trigger board's messages and limits follow the maintainer's
  line that Panopticon's part ends at the board's TTL outputs (`64786b1`).
  Dialogs say to switch off what the stimulation pins drive, not to key off a
  laser. An external-trigger profile refuses `board_fqbn` and `board_max_pin`.
  After an upload timeout Panopticon waits for the flashing tool of each
  common arduino-cli core, not only avrdude, and never kills one at quit.

Dead ends, do not retry:
- Validating a fix with headless probes and suites alone (the ring leak passed
  them all, so drive the real GUI through repeated acquisitions).
- Patching the FLIR witness one edge case at a time (each round found another,
  and the conservative rule replaced it).
- Judging the lens-fit views again against a refit with every view
  re-admitted each round (it cycles between two fits, as on cam7 of the
  2026-09-25 take).
- Starting a poor few-view pair's stereo fit from the pair's PnP-medoid pose
  (cam1-cam4 and cam1-cam9 of 2026-09-21 went from 134 and 42 px to 172 and
  171 px).
- Fitting each lens on every view within the cut in the solve (13.4 minutes
  on one camera of 724 views, with LU).
- A final lens fit from one start only (OpenCV's guess put 2026-09-23's cam4
  at 1824, and a reference that was off took a test take's fit to 22).

---

## 10. The encoder settings and the codec evaluation (30 September 2026)

- 2026-09-30: The profile's quality never reached the real-time encoder
  (`0c40761`). PyNvVideoCodec ignores `qp`, so every recording since the
  real-time path was built used the library's default. That default is exactly
  `constqp` P 28, B 31, I 25: the output is byte-identical for H.264, HEVC and
  AV1. A true QP 21 is about 15 times larger (79 Mbit/s per camera) because it
  encodes the sensor noise, and no single QP matches the default's quality
  without 16-31% more bitrate. The ladder now passes `constqp`, the default
  quality is 28, and 300 of 300 frames decode identically to before. The
  libx264 fallback and the post-hoc writers, which had honoured 21, now take
  28 too. A launch check proves the quality from the bitstream.
- 2026-09-30: OpenCV's frame seeks drifted on every recording (`0c40761`).
  The encoder was never given the frame rate, so the stream's timing said
  30 fps and the remux gave the last frame 1/30 s (427 ticks against 128).
  The mp4 then read 99.98686 fps, and `CAP_PROP_POS_FRAMES` on a 17,774-frame
  recording returned the frame asked for up to about 3,000, the next one from
  5,000 and the one after from 13,000. sleap-io reads through OpenCV first.
  Passing `fps` fixes the timing for H.264, HEVC and AV1. Applying
  `h264_metadata=tick_rate` in the same remux leaves the last frame at 384
  ticks, so the retag has to go on the elementary stream before the remux.
- 2026-09-30: `gui_app/retime.py` fixes recordings made before that
  (`e57b092`). On a copy of the 2026-09-29 cam4 video it took 4 s, every one
  of 17,774 frames decoded identically, and 14 of 14 seeks were exact.
- 2026-09-30: Codec evaluation, no code change. The source was 600 raw frames
  from each of the nine cameras, at the recording `.pfs`, free-running on the
  empty lit rig. The production encoder ran with the codec swapped in, scored
  by Y-plane PSNR and SSIM against the raw frames. At equal PSNR the rig needs
  37.1 Mbit/s in H.264, 32.1 in HEVC and 15.1 in AV1 (constqp 110), so AV1
  saves 59%. The H.264 figure, 16.7 GB an hour, is close to the 17.9 GB of real
  recordings with mice. Nine unpaced
  encoders at P3 reach 1,432 fps in H.264, 964 in HEVC and 1,581 in AV1, against
  the 900 nine cameras at 100 fps need. HEVC keeps its savings only at P3. The
  grab-thread GIL wait (about 11 us mean, 280-290 us p99) and the encoder
  thread's CPU (about 2 ms a frame) do not depend on the codec. Chrome 153
  and Edge 154 play, seek and WebCodecs-decode all three. OpenCV 4.13's
  Windows wheel decodes AV1 at 40 fps and seeks it in about 1.1 s (H.264:
  135 fps, 52 ms), while PyAV's dav1d decodes it at 905 fps. Quick Sync on the
  285K carries about 470 fps of 1920x1200 AV1 across nine streams, roughly
  half the rig's load.
- 2026-09-30: Two range findings, no code change yet. The real-time stream
  carries the camera's full 0-255 range with no range tag, so every reader
  assumes 16-235 and stretches it. Below 16 goes to 0 (1-6% of the rig's
  pixels), and OpenCV's view of a QP-28 file scores 29.5 dB against the raw
  instead of 38.75 dB. The ffmpeg paths (libx264, `raw.bin`, the raw tail,
  alignment) compress the range instead, storing Y = 16 + raw x 219/255. A
  camera on one path therefore looks different from one on the other.

- 2026-10-01: The encoder settings passed the real GUI (`4382169`). Record
  92 s, record 64 s, calibrate 33 s and Solve ran in one process: nine cameras,
  forced 0, and private memory back to 12.9-13.0 GiB after each acquisition.
  Every video's frames lasted one period, and OpenCV read exactly 100 or
  30 fps and landed every seek. The Solve failed as it should, since only cam8
  saw the board, which lay still.
- 2026-10-01: Videos keep the camera's 0-255 values and declare full range
  BT.709 (`c270944`). Every ffmpeg writer keeps the values with an explicit
  `scale`. The real-time remux writes the description into NVENC's stream with
  `h264_metadata`, and the mp4 carries it in its `colr` box. Chrome ignored a
  bare range flag, in the stream or in the box, and honoured it only once the
  primaries, transfer and matrix were declared too. After the `scale` filter,
  `-color_primaries` and `-color_trc` on the command line did not reach the
  stream, so `setparams` sets them on the frames. In the real GUI, record 61 s,
  record 45 s and calibrate 21 s gave nine cameras of videos tagged full range
  BT.709 (`75dc931`). OpenCV returned the stored values exactly, down to 2 where
  it had shown 0 before, and LUC3D's WebCodecs path (mediabunny in Chrome)
  read `fullRange` with the stored values. Older recordings declare no range,
  and `retime` leaves them so.

Dead ends, do not retry:
- Scoring a video against its raw frames through `format=gray` (the range
  conversion costs about 9 dB) or with `setpts=N` on inputs of different time
  bases (frames pair off by one).
- Retagging the stream's timing in the same remux that builds the mp4 (the
  last frame keeps a wrong duration).
- Declaring the full range alone (Chrome ignores it without the primaries,
  transfer and matrix).

---

## 11. Joint refinement of the calibration (4 October 2026)

- 2026-10-04: Why the Solve scored worse than calibrat3 (measurement, no code
  change). The reference rig's 2026-10-01 sweep has nine cameras and 16,407
  frames. On it, aniposelib's triangulation of aniposelib's own corner
  detections put the at-rig solve at a median reprojection error of 1.50 px
  (95th percentile 4.06) on 107,817 observations. It put calibrat3's solve of
  the saved video at 0.15 px. The error grew with tree depth, from 0.53 px at the
  reference camera to 2.52-2.55 px at cam3 and cam5, three and four links
  out. The cam9-cam8 edge had 5 shared frames, and five of the six worst
  cameras hung below it. The chained focal lengths ran 1-4% below
  calibrat3's.
- 2026-10-04: The solve refines every lens, camera pose and board view
  jointly after the tree (`c406eef`). On the same sweep it took the median
  from 1.50 to 0.17 px (95th percentile 4.06 to 0.55, every camera 0.14 to
  0.23 px), against calibrat3's 0.15 px on the same observations. On every
  frame of the take (758,665 observations, most of them views the refinement
  never fitted) it scored 0.17 px too. It moved the focal lengths to within
  about 0.5% of calibrat3's, and the floor step's five cameras agree on the
  lying board within 1.0 mm and 1.07 degrees, from 4.0 mm and 1.26 degrees.
  The step took 53 s on 1,109 views and 126,747 corners, and the whole solve
  98 s against 44 s (Linux, OpenCV capped at 8 threads). A synthetic
  six-camera rig was started 4% off in focal length and up to 40 mm off in
  position. The refinement brought every focal length back within 0.5 px,
  every camera centre within 0.3 mm and the median error to the noise floor.

- 2026-10-05: The refinement's first round fits every corner (`ba304bd`). Its
  first round had kept only corners within 20 px. A camera the chain had
  misplaced had all of its corners beyond that, so it was held where the
  chain put it while the others lowered the median. On a synthetic
  six-camera rig with one camera misplaced 3 or 10 degrees, the old rounds
  accepted a 0.41 px median with that camera at 51 and 206 px. The keep-all
  first round brought it to 0.35 px and 0.1 mm. On the 2026-10-01 sweep the
  independent score is unchanged (0.168 px) and the step takes 60 s
  instead of 53 s.

Dead ends, do not retry:
- A generic sparse least-squares solver for the joint refinement (scipy
  `least_squares`, TRF with a sparse finite-difference Jacobian). It ran
  625 s and had not converged at its evaluation cap. Levenberg-Marquardt
  with the views eliminated converged in 55 s.
- Building the refinement's normal equations with per-corner `einsum` and
  `np.add.at` (twice the time of per-camera BLAS products and sorted sums).

---

## 12. Cameras lost during a GUI solve (5-12 October 2026)

- 2026-10-05: In the GUI validation of the joint refinement, cam2, cam5 and
  cam9 stopped delivering preview frames about 3 s into a Solve's corner
  detection. They stopped within 0.15 s of each other, one on each NIC port
  and switch. Their preview grab threads re-armed about 50 s later, and every
  re-arm failed with "The camera device has been physically removed". The
  next Calibrate was refused, because those cameras would not go into trigger
  mode. A relaunch reopened all nine without a power cycle. The System and
  Application event logs held nothing for that minute. Two concurrent CLI
  solves beside the preview, and an exact replay of the sequence, did not
  reproduce it. Measured on the rig; no code change.
- 2026-10-09: On an operator's second Solve of the day, all nine cameras
  stopped delivering between 12:20:01.6 and 12:20:02.5, 7 s into corner
  detection. The last result from three of them was an incomplete buffer, so
  packets were being lost as they went. The event logs were empty again, and a
  relaunch reopened every camera. The first Solve that day, ten minutes
  earlier, held the preview at exactly 30 fps throughout. That made 2 losses
  in about 14 GUI solves, and the solve itself finished both times. Measured
  on the rig; no code change.
- 2026-10-09: The 50 s between the silence and the first re-arm is the
  preview's own ladder: 25 timeouts of 2000 ms. On 10-05 it had been read as
  the host starving the grab threads, which it does not show. Read from the
  code, with no code change.
- 2026-10-09: The GUI process ran at Normal priority, the same as the solve
  and its detection workers, which hold every CPU at 100%. pylon's threads in
  the GUI process (packet receive, the control link that keeps each camera
  attached) had no precedence over them. With the GUI previewing nine cameras
  at 30 fps and nothing else running, CPUs 0 and 1 already spent 34-38% of
  their time in DPC. The cause is not proven. Measured on the rig; no code
  change.
- 2026-10-09: Three changes (`1196c64`). The solve lowers itself to below
  normal priority, and its pool workers inherit it (checked with psutil). A preview
  grab thread asks the backend on each timeout whether pylon has given the
  camera up (`is_removed`, pylon's `IsCameraDeviceRemoved`) and ends at once
  if so. Without that member a silent preview re-arms after 10 s instead of
  50 s. The window reopens every camera when a preview camera is lost, after
  the solve finishes, at most 3 times in 10 minutes. A `[solve-watch]` line
  every second of a solve records the load and each camera's preview rate,
  so the next loss can be timed against them.
- 2026-10-09: The rig test of `1196c64` in the GUI. The first Solve, on a copy
  of the 12:19 take, dropped all nine cameras 32 s into corner detection,
  with the solve at below normal priority. The window waited for the solve
  and then reopened all nine in 16 s, in the same process, and the Record
  after it was clean. So the reconnect works, and the priority does not
  prevent the loss. Measured on the rig.
- 2026-10-09: What the `[solve-watch]` lines showed. The network card's
  receive DPC on CPU2 took about 19% of that CPU with the preview alone, and
  70-100% while the solve's detection held every CPU at 100%. When the
  cameras dropped, it fell to 5% while the solve stayed at 100%, so the DPC
  was camera traffic. Measured on the rig; no code change.
- 2026-10-09: A load test with the preview alone. 24 below-normal threads
  doing arithmetic held every CPU at 100% for 40 s and left the DPC at
  15-18%. 24 processes copying memory raised CPU2's DPC from 18% to 50% and
  CPUs 0 and 1 to 36%, with incomplete buffers and silences on cam3. So
  contention for memory bandwidth stretches the receive DPCs, and the
  solve's nine video decoders push them to 100%. A DPC preempts every
  thread, so no priority protects a streaming preview. Measured on the rig;
  no code change.
- 2026-10-12: The preview pauses for the whole solve (`d3b5bc9`, `59861aa`).
  At Solve the window stops every preview grab thread and starts the solve
  only once they have stopped. The cameras stay open, and `resume_preview`
  brings them back when the solve ends. Rig test in the GUI, in two
  processes. The first ran Record twice, Solve and Record. The second ran
  Record twice, Solve twice, Record, Calibrate and Record. All three solves
  were of the 7,715-frame take that lost all nine cameras on 10-09. Each
  solved 9 of 9 cameras, 0.77 -> 0.37 px, in about 2 min 10 s. The preview
  stopped in 0.15 s. The busiest CPU's DPC share stayed at 11% or less
  through detection, with every CPU busy, against 70-100% with the preview
  streaming, and peaked at 17-20% in the refinement. No camera was lost, and
  the preview was back at 30 fps 0.2 s after each solve. Every acquisition
  had 0 forced drops, and the GUI's memory went back to about 12.9 GiB.
  Measured on the rig.

---

## 13. The Focus window (12 October 2026)

- 2026-10-12: The Focus window, added on 10-09 because cam1's soft lens
  passed the preview and the coverage HUD, showed the selected camera as a
  crop around its decoded markers, magnified by a whole factor. When few
  markers decoded, the crop jumped from tick to tick and its magnification
  changed, and the operator found the flicker unbearable. Now (`40cc679`)
  the view is the camera's whole frame, scaled to fit, with a box around the
  decoded markers that stays dashed for a second after a reading with none.
  While the window is open the main preview stops repainting, to leave the
  UI thread to the window. The totals are counted from the board object
  instead of `board_x` and `board_y`, so a board of any size and layout
  counts its own.

---

## 14. The pair figures after the refinement (12 October 2026)

- 2026-10-12: A 9-camera calibration fitted every camera to 0.28-0.43 px
  after the joint refinement. Leave-one-out triangulation on its detections
  put every camera at 0.15-0.50 px (0.20 px overall). Yet its plot showed one
  red bar of 265 px, and the log told the operator to check the board
  config. cam2-cam6's own stereo fit had failed, while the tree went around
  the pair and the refinement fitted it. The plot, the warnings and
  `poorly_placed` graded each pair's own fit. Now (`59cb650`) they grade the
  pair's error under the calibration written: the board fitted to every view
  the pair shares, with the lenses and poses held. Every pair of that
  calibration reads 0.40-0.55 px, cam2-cam6 0.47 px. Moving cam6 20 mm along
  the 435 mm cam2-cam6 baseline reads 4.04 px. A two-view triangulation was
  tried first and read 0.08-0.22 px, but a camera moved along its pair's
  baseline leaves that pair's epipolar geometry unchanged, so it cannot see
  that error.

---

## 15. Elbows and knees on the mouse skeleton (12 October 2026)

- 2026-10-12: The reference mouse skeleton gains elbows and knees, at the
  maintainer's request (`694faca`). `r_elbow`, `l_elbow`, `r_knee` and `l_knee`
  are appended as nodes 20-23, so every existing node keeps its index and the
  labels made on the 20-node skeleton stay valid, with the new nodes
  unlabelled. Each limb is a chain, shoulder-elbow-front paw and
  haunch-knee-hind paw, in place of the direct shoulder-paw and haunch-paw
  edges, and the seven left/right pairs are symmetries for flip augmentation.
  SLEAP 1.3.3 wrote the file: sleap-io 0.9.2's `save_skeleton` loses the node
  order on reload.

---

## 16. Stimulation indicators (12 October 2026)

- 2026-10-12: The applied paradigm became visible outside the editor
  (`123e2c2`). A yellow bolt beside Record shows while the next recording
  runs a paradigm.
  It is derived from `_sketch_for`, so it is off at launch, and an Applied
  empty canvas, which compiles to the recording-only sketch, turns it off.
  During a recording that carries a paradigm, an Expected stimulation panel
  appears under the Display sliders. It draws the canvas in miniature,
  lights the block each chain should be running and counts down the time
  left in it. Its time is the newest displayed frame's block ID, through
  `stim_trace.chain_progress` at `t = (unwrapped_blockid - 1) / fps`, the
  time base of `stim_trace.csv`. A wall clock started at the arm would run
  ahead by the board's start-up time, and drift. The panel shows the
  paradigm's expected state, not a measurement, because the board reports
  nothing back during a recording. In the editor, an amber note under Apply
  says to apply before attaching the fiber, since a flash floats the pins
  for a second or two. It stands there rather than in a dialog, because a
  dialog is dismissed once and then not read again. The canvas gained scroll
  bars and a Fit button, and its scene now grows to hold every block. A
  loaded file could place a block past the old fixed 6000 x 6000 scene,
  where it could be neither scrolled nor panned to, so Load now fits the
  view to the graph. After an empty Apply the editor's status says recordings
  run without stimulation, where it used to say "press Record to run
  paradigm". Validated on the reference rig in the GUI, with the laser off
  and the IR LED on pin 53 as the witness. The run was Apply (bolt on), two
  34 s recordings, Test, then an empty Apply (bolt off, the recording-only
  sketch on the board). The paradigm ran 5 s off, 10 s of 2 Hz with 250 ms
  pulses, 5 s held on and 5 s off. In every camera of both recordings, each
  of the 21 LED rises and 21 falls landed on the trigger `stim_trace.csv`
  gives it. The LED's state agreed with `pin53_ttl` on every frame but three
  single frames on cam2. That camera sees the LED dimmest, and its view
  flickered there by about half the LED's contrast. The panel named the
  trace's block at the block ID it was drawn from in 132 of 132 samples.

---

## 17. The ultrasonic microphone's gate, and collected folders (16 October 2026)

- 2026-10-15: An Avisoft UltraSoundGate microphone joined the reference rig.
  Avisoft-RECORDER records on its DIN input, wired to pin 51 of the trigger
  board, and a stimulation block held the pin high. Each flash left two short
  files, of 1.5 s and 0.9 s. The DIN input reads a floating line as high, and
  the pin floats through two resets per flash: the upload's, and the one when
  the port reopens after it. The recorder keeps the DIN level in the lowest
  bit of every sample, which was high for exactly each gated stretch. No code
  change.
- 2026-10-16: The gate became a profile field of its own, with a folder
  collector beside it (`f6c54b2`). `gate_pins` are held low from boot and
  raised right after a recording's first trigger edge. They drop with the
  last trigger pulse when the stop arrives. A calibration, a bench Test and
  the probes leave them low. The start command carries the gate after the
  frame rate, and the RDY line reports its state, so a sketch without the
  gate refuses a gated start. A profile without gate pins compiles the same
  sketch, byte for byte, so no other rig was reflashed. `collect_dirs` names
  folders another program writes into. Every file there that changed during
  a recording moves into a folder of the same name in the recording folder,
  once its writer has let it go. The reference profile gates pin 51, lists
  it in `stim_safe_pins` as well, and collects `data/usv`. Checked in the
  simulated GUI, by an arduino-cli compile for the Mega and on the reference
  rig. There a calibration acked the gate low and two recordings of 10
  minutes acked it high. Each recording's .wav, of 303 and 307 MB, moved into
  its `usv` folder with nothing left behind and no warning. The short files
  at each flash need a pull-down on the gate line, since no sketch runs
  during a reset.

---

## 18. The coverage display's pair count (16 October 2026)

- 2026-10-16: A calibration read READY at connectivity 44.9 against a floor of
  30. Its solve then split the rig at its weakest cut, cams 1, 4, 7 and 9
  against the other five, and dropped the four. The display counted a pair's
  co-detection whenever both cameras decoded 5 markers in one tick. The solve
  pairs two views only when they share 6 ChArUco corners. Decoding the take's
  hinted frames as the solve does, cam1-cam3 had 26 marker co-detections and
  no shared view, cam1-cam2 20 and 3, and cam8-cam9 12 and 1. Counting shared
  markers would not have helped: cam1-cam3 shared 6 or more markers in 3 ticks
  and no corners in any. The display now counts a pair only on 6 shared
  corners, interpolated through the solve's own call (`3fd7e51`). That costs
  0.3 ms a view against 9.3 ms for the markers. Recounted that way, three
  earlier takes whose solves crossed the cut on 5 to 8 views read
  connectivity 0, as did the split take. The take of 14 October, whose solve
  crossed the cut on a full-strength pair, read 17. The reference profile's
  floor therefore drops from 30 to 15. On the reference rig the next
  calibration read READY at connectivity 19.7 after 4 min 50 s. Its solve
  kept all nine cameras, crossed the cut on cam2-cam4 with 25 shared views,
  and refined to a median error of 0.39 px.

Dead ends, do not retry:
- Raising `calibration_min_connectivity` on a graph counted by markers: the
  cut's marker co-detections were views the solve could not pair.
- Counting a pair by the markers its two views share (no corners in common in
  ticks with 6 or more shared markers).

---

## 19. The recorded time in the sidebar (23 October 2026)

- 2026-10-23: The sidebar shows how long a recording has run, to the left of
  RECORDING on the state label's row (`a4ee5b6`). It reads M:SS, and H:MM:SS
  from an hour. The time is `(block ID - 1) / fps` of the newest displayed
  frame, the Expected stimulation panel's time base, rather than a clock
  started at Record. A clock would count the board's start-up time and every
  second spent waiting for an external source, and the block ID gives the
  length the videos will have. It refreshes every 500 ms and hides at the
  stop. Checked offline in the widget, stimulation and simulated-rig GUI
  suites.

---

## 20. Closed-loop zone stimulation (18 November 2026)

- 2026-11-18: Real-time place preference needed stimulation that follows the
  animal: a block that pulses only while a mouse is in a zone drawn on one
  camera, the reference rig's top-down cam5. The paradigm ran on the trigger
  board with nothing coming back from the host. The sketch's `loop()` also
  took any serial byte during a recording as a new configuration. It dropped
  the cameras' and stimulation pins, waited 500 ms and restarted its trigger
  count. Zone blocks (`57cab81`) read a zone byte, `Z` or `z`, at the top of
  `loop()`, before that branch. Only sketches with a zone block carry the
  code, and every other sketch is the same text, byte for byte (four
  compared with master). A sketch without zone blocks takes the byte as a
  command whose frame rate never arrives, and stops triggering. So the host
  writes zone bytes only to the sketch the board's last ack named. The board
  turns the zone off 250 ms after the last byte. The zone sketch compiles for
  the Mega in 6,658 bytes of flash and 477 bytes of RAM.
- 2026-11-18: The tracker, the Zone window and the record (`76326e9`). One
  grab thread publishes a full-resolution frame at `rate_hz`. A worker
  process in its own Python finds the mice, so neither the GPU runtime nor
  its Python work enters the capture process. ONNX Runtime 1.32 with CUDA 13
  runs on the RTX 5080. The full two-stage 14t export took 12.9 ms a frame
  there (median, with a suite loading the CPU). The threshold tracker takes
  1 ms. The window resends the zone every 50 ms and needs 2 frames in and 3
  out. It writes closed_loop.csv and closed_loop.json, and stim_trace.csv
  gains a `zone_in` column from them. Checked in the simulated window: the
  two refusals, the tracker's start, and a recording with the zone on the
  mouse and one with it off, in one process. Not yet run on the reference
  rig.
- 2026-11-18: The model, with no code change. 14t, the 3dpose detector, takes
  three channels. They are the frame, the frame minus the median of about 60
  keyframes from the whole recording, and the frame 10 triggers later minus
  the one 10 before. Live, neither the later frame nor the background
  exists. The homecage model takes the plain frame, and had been run on cam5
  on 28 September. It kept the free mouse in 13% of 354 frames: the backlit
  floor makes a mouse a black silhouette, which its training video never
  showed. A centroid model on cam5's raw frames was trained from 14t's labels
  instead: 145 images, 344 mice, 40 sessions, scored 5-fold by session.

- 2026-11-18: A review of the branch before its first rig run (`46eabf4`). The
  zone sketch's reconfigure test now consumes a zone byte at the head. A
  byte that arrived in the microseconds between the drain and a second
  `Serial.available()` entered the branch, and `readPins()` then skipped
  every later zone byte, triggering nothing until the stop. At 20 bytes a
  second that is once in minutes to tens of minutes of recording. The
  simulated board takes zone bytes as they are written, so it could not
  show it. The trace now follows the sketch's anchor: on a 1 Hz train, a
  mouse back within the second had its pulses traced a second early. A
  final watchdog lapse is recorded, and a recording's loop is never
  replaced. A dead worker ends its loop and its tap, and the tap copies into
  buffers touched in advance. Quit stands the board down before the tracker
  closes. The zone sketch compiles in 6,688 bytes.
- 2026-11-18: The model on the rig (`8ba4f42`). The 3dpose profile tracks
  cam5 with the one-channel centroid model, kept on the rig PC with its
  tracker environment. On the RTX 5080 the worker tracks a frame in 5.8 ms
  (median). Against the 9-camera tracking projected into cam5, it misses a
  dark mouse in 5% of frames (14t 1%), mostly for one frame, and a white
  CD1 in 27%. So the zone waits five tracked frames before it turns off,
  and detections count from 0.3. The capture-cost check of
  test_mp_sim_e2e (300 us per frame) failed on master as on the branch, at
  medians of 297 to 304 us across three runs each.
- 2026-11-18: Named zones (`bd61bbf`). At the rig, Isaac asked for the zone
  to be drawn in the stimulation editor, on any camera, and for more than one
  zone. The shapes were to include rectangles and ellipses beside polygons,
  with handles to resize them, and copy and paste. A zone is now a set of shapes on one camera, named by a
  letter from A to P, and each zone block follows one zone. The zone byte is
  the zone's letter, a capital while a mouse is in it and lower case while
  none is. The sketch keeps a bit and a watchdog for each zone a block uses,
  and consumes any other letter. The window taps every camera a zone is
  drawn on and resends each zone on its own clock. Zones are saved with the
  paradigm. After Apply, the preview outlines the applied zones on their
  cameras. Zones and mice are drawn in saturated colours, since white and
  black vanish on these cameras. `closed_loop` lost its `camera` key, and
  the Zone window and its sidebar button are gone. The editor has run only
  on the simulated rig.
- 2026-11-18: The named-zone sketch on the rig, before that commit (no code
  change). An IR LED in the middle of the field followed pin 53, and a zone
  A block on that pin ran at 2 Hz with 250 ms pulses. A 60 s schedule of zone
  bytes went through `send_zone()` while the nine cameras recorded 6,048
  triggers each, none forced. On the seven cameras that see the LED well
  (cam5 and cam6 see it faintly), it never lit while the zone was out. While
  the zone was in, it was lit half the time at 2.0 pulses a second. Bytes for
  a zone B, which the sketch had no bit for, changed nothing. Once the bytes
  stopped, the last lit frame came 0.28 s later. About 400 bytes a second for
  8 s left the block IDs contiguous. The first lit frame came 13 to 26 ms
  after the first `in` byte. cam1, cam4 and cam5 each failed 7 grabs, and the
  kick-out kept them aligned: the same three cameras lost frames in the
  October calibrations.
- 2026-11-18: The body-centre model (in `bd61bbf`). The first model's
  centroid was the middle of each mouse's box, which the tail stretches.
  Isaac retrained it with the centroid at the mean of the keypoints off the
  tail. It was scored over 12 whole sessions, every 20th frame without a hand
  in the arena, against the 3D tracking projected into cam5 and reduced the
  same way. A dark mouse was within 25 px in 98.2% of frames (first model
  85.7%) and missed in 1.1% (5.0%), for 0.3 s at the median. A white CD1 was
  missed in 24.7%, in runs of up to 27 s, so a zone cannot follow a CD1. On
  the RTX 5080 it takes about 6.5 ms a frame.
- 2026-11-18: One model for all nine cameras (`acb15e1`). Zones can now be
  drawn on any camera, and the cam5 model had seen no other view. gnu trained
  the same network on raw frames from all nine cameras, unmirrored. It was
  scored against the 3D tracking projected into each camera. A dark mouse was
  within 25 px in 93.0% (cam7) to 99.0% (cam5) of frames and missed in 0.3%
  (cam5) to 5.9% (cam7). On cam5 it beats the cam5 model (0.3% missed against
  1.1%). A white CD1 was missed in 16 to 29% on six cameras, and in 61 to 80%
  on cam2, cam4 and cam9. Through the window's worker on the RTX 5080 it
  takes 6.3 ms a frame on every camera. 14t's offline centroids sit 50 to
  64 px from the body centre (median, every camera, both body models), on
  the head in the frames looked at. They cannot score a body-centre model.
- 2026-11-19: The first closed loop on the rig, and a second zone on one
  camera (`eb0d977`). Isaac drew a rectangle on cam5 around the IR LED on
  pin 53, with a 20 Hz block of 100 ms pulses, so the pin stayed high while
  the zone was in. He then moved his hand into the zone and out, through a
  40 s recording. The tracker took the hand for a mouse, which is fine for a
  test. Zone A turned on six times, for 13 s in all. On five cameras the LED
  followed the expected trace at a correlation of 0.94 to 0.98, and on cam1
  it matched in 99.5% of frames. The LED changed 10 to 30 ms after each of
  the 12 zone events. No frame was dropped, with two kicked triggers. In the
  editor, a second zone could not go on zone A's camera. New zone went to
  the cameras page, whose save of the draw page reselected zone A. The click
  on the same camera then reopened zone A. The tests had only tried another
  camera. New zone on a camera's page now starts the zone there.
- 2026-11-19: Five zones on five cameras with a mouse (no code change). Isaac
  drew a zone on each of cam5, cam4, cam1, cam2 and cam7, and gave each its
  own 50 s block on pins 50, 52, 53, 54 and 55. The IR LED was on pin 53,
  which zone C on cam4 drove. A mouse ran through a 150 s recording. The
  window tracked the five cameras at 10 Hz each and found no mouse in 0%
  (cam5) to 10.6% (cam2) of tracked frames. On six cameras the LED matched
  pin 53's trace in 99.93% of frames, and switched 10 to 20 ms after each of
  zone C's six changes. Once the blocks ended at 50 s, the LED never lit,
  though the mouse was in zone C for 46% of the rest. Tracking went on to
  the stop. No frame was dropped or forced. Failed grabs came in bursts on
  three cameras at once, always the same groups of three (cams 1, 4 and 5,
  cams 2, 3 and 6, cams 7, 8 and 9), whichever cameras were tracked. The same bursts hit cams 1, 4
  and 5 in the LED run without tracking.
- 2026-11-19: Expected stimulation lights a zone block only with a mouse in
  its zone (`8a2d43c`). Isaac asked for it, and for the panel's blocks to
  show their parameters. The running block keeps its yellow outline either
  way. Each block is labelled with its pin and zone, what it drives and its
  duration, as many lines as fit.

Dead ends, do not retry:
- Feeding 14t's three-channel input live (it needs a frame 10 triggers ahead
  and a background from the whole recording).
- The homecage model on the backlit cam5 floor (missed the free mouse).

---

## 21. The to-do list of 19 November (19 November 2026)

- 2026-11-19: The burst losses follow the network adapters (no code
  change). probe_network's discovery puts cam1, cam4 and cam5 on Ethernet 4
  (192.168.3.x), cam2, cam3 and cam6 on Ethernet 5 (192.168.4.x), and cam7,
  cam8 and cam9 on Ethernet 3 (192.168.5.x), one switch each. In the
  19 November closed-loop recording, every failed grab came in a burst on
  the three cameras of one adapter at once. The losses of the 12 October
  calibration, on cam1, cam4 and cam5, were the same adapter. So the frames
  are lost at an adapter or its switch, not at a camera. Which of the two is
  still open.
- 2026-11-19: The status bar showed "Camera graph..." through the whole
  joint refinement and the floor step (`a6699d8`). The calibration worker
  forwards only lines that start with a prefix it lists, and neither
  stage's heading was listed. Both are now, so every stage `1_calibrate.py`
  prints a heading for reaches the status bar.
- 2026-11-19: The capture core pool ignored hyperthreading (`db4f56e`). It
  listed the performance cores in logical order, which puts a core's two
  hyperthreads side by side. On an i9-13900H's layout with CPU 0 excluded,
  the first six grab threads went to four physical cores while two stood
  idle. The pool now takes one logical CPU of every core first, by the
  CoreIndex Windows reports, then the second hyperthreads. On the reference
  rig's 285K, which has no hyperthreading, the pool, its order and every
  placement are identical before and after. No hyperthreaded computer has
  run it.
- 2026-11-19: The disk estimate budgeted 4,600 bytes per H.264 frame, and
  243 of the 246 recordings on the rig's computer averaged more
  (`f355087`). Over their 2,214 videos, 16 September to 18 November, the
  median video held 6.8 KB per frame and the 90th percentile 8.5 KB. The
  largest held 18.9 KB. A recording's cameras together averaged 1.1 to
  13.6 KB, both extremes on 16 September, before the lighting changed. The
  budget is now 14,000 bytes, above every recording, so nine cameras at
  100 fps are budgeted 45 GB an hour. The raw ratio the encoder refusals
  quote falls from about 500 to about 165.
- 2026-11-19: The Focus window's minimum grows to fit its tiles
  (`646da2c`). At the fixed 980 x 640 minimum, nine tiles in three columns
  need 1056 px beside the camera view. The fixed minimum overrode the
  layout's, so the view kept its own width and covered cam3, cam6 and cam9.
  The minimum is now 980 x 640 or what the layout needs, whichever is
  larger: 1056 x 640 for nine cameras, 1254 x 713 for sixteen. The window
  still opens at 1400 x 820 and looks the same there.
- 2026-11-19: Solve in a 1000 px window (`7bd7003`). Each of nine panes is
  240 px wide, and the pause notice is 236 px on one line, so each pane's
  notice ran on into the next. The notice now wraps into lines of about
  equal length, 12 px clear of the pane's sides. The status line after a
  solve, 1157 px with its path, lost its end at the bar's edge: the floor
  cameras, an unreliable camera, the notes. The status bar now elides a long
  message's middle and shows it whole as a tooltip. At 1600 px both look as
  before. Checked in renders and the suites, not yet in the GUI.
- 2026-11-19: Closed-loop screenshots (`3b243e1`). make_screenshots.py
  gained a `zones` mode that opens the window on the rig with the trigger
  board untouched, draws zones in the real zone editor and grabs it. The
  preview's outline appears only after Apply, which flashes the board, so
  that figure marks the zone applied without an Apply. Since the gate pin
  was added, the stimulation figures had put their blocks on pin 51, the
  microphone's gate, which Apply refuses. They take the first safe pin that
  is not a gate pin now. No mouse was in the arena.
- 2026-11-19: Filming the editor at 960 px showed Create Block cut to
  "sate Blc" (`14e02ec`). In zone had widened the parameter row to about
  1025 px, past the editor's 860 px minimum, and the splitter let the row
  shrink below its own minimum. The editor is now never narrower than the
  row. The two stimulation GIFs were filmed again on the simulated rig, at
  1040 px (`a9c84ea`).
- 2026-11-19: Schematics (`ec79b20`). Isaac asked for schematics with the
  to-do list. The trigger board's wiring figure in INSTALLATION.md gains a
  gate pin wired to a recorder, with a pull-down to GND at the recorder's
  end. It also gains an LED in parallel on the stimulation pin, the way to
  check what the board delivered. A new figure opens CLOSED_LOOP.md. It runs
  from the tap at `rate_hz` through the tracker process and the zone logic's
  four settings to the board. There, one byte per zone, resent after 50 ms,
  sets the sketch's bit, and a 250 ms watchdog clears it. Every fact on both
  figures was read from the code, the profile or the docs. The LED's
  resistor is drawn without a value and comes from no page. The generators
  stay local.
- 2026-11-19: The live tracker on TensorRT in fp16 (`9263ffc`). A
  collaborator proposed six speed-ups from sleap-nn and campy-live. We timed
  them on the rig first, on 200 camera-frames of the closed-loop recording,
  with the GPU otherwise idle. Per frame, ONNX Runtime's CUDA provider took
  5.8 ms, one call for five cameras 6.4 ms, and a CUDA graph 5.2 ms. The
  model is bound by arithmetic at 1920 x 1216, so neither batching nor
  graphs pay. TensorRT took 3.2 ms in fp32, with identical detections, and
  1.5 ms in fp16. ONNX Runtime 1.32's provider links TensorRT 10, so
  TensorRT 11 does not load.
- 2026-11-19: The fp16 engine needed the model exported again by sleap-nn
  0.3.5 (in `9263ffc`), which keeps a confidence peak that is a flat top of equal pixels.
  With the 0.1.0 export, fp16 changed the count of mice in 42 to 58 of each
  camera's 1,500 tracked frames of the recording. With 0.3.5 it changed 1 to
  15, the same as fp32 on the compressed video, and every zone decision
  matched fp32's. In fp32 the two exports agree exactly: gnu found the same
  4,183 detections in 1,800 frames of two sessions the model never trained
  on, with no centroid moved. The 0.3.5 export also bakes in a peak
  threshold of 0.2: a weaker peak comes back as a confidence of -1e9, so
  closed_loop.csv no longer holds detections below 0.2. In the window on the rig, five zone cameras at 10 Hz
  while nine cameras recorded: 8.07 ms a frame with CUDA (median, p99
  12.9), 2.42 ms with TensorRT fp16 (p99 5.8). Neither dropped a frame or
  lapsed a watchdog. The first second was no slower than the rest, so the
  encoder keeps the GPU's clock up and nothing holds it. Live poses (a
  top-down pair) wait for a pose model trained on the cameras' raw frames.

Dead ends, do not retry:
- One tracker call for all the zone cameras: slower per set than a call per
  camera for this model (32.2 against 28.7 ms for five cameras, idle GPU).
- CUDA graph replay for the tracker: 10% at best on CUDA, nothing on
  TensorRT.

---

## 22. Live poses and pose rules (23 November 2026)

- 2026-11-20: What a live pose costs (no code change). gnu trained a
  25-node centered-instance model on the same labels as the body-centre
  centroid model, with 384-pixel crops, and sleap-nn 0.3.5 exported the two
  together. On the rig's idle RTX 5080, one frame per call, TensorRT fp16
  took 3.2 ms a frame, against 1.5 ms for the centroid model alone. CUDA
  took 16.8 ms. The centered-instance model on its own took 0.7 ms for one
  crop and 1.9 ms for six. On 40 frames with one mouse each, fp16 found the
  same mice as CUDA fp32, with keypoints a median 0 px and at most 4 px
  apart. The pair's TensorRT fp32 engine built, then stopped at its first
  frame with CUDA error 716, a misaligned address.
- 2026-11-23: Live poses and pose rules (`92c1146`). The tracker worker
  reads a top-down export, and each detection carries its keypoints, named
  from the export's metadata. A zone's pose rule decides which animals
  count: the body centre in the zone by default, the nose in the zone, or a
  rule from the file the profile names. The 3dpose profile runs the pose
  model in fp16. Its centroids match the centroid model's, identical on CUDA
  and within 2 px in fp16, so zones on the default rule decide as before.
  The rig's rule file, `profiles/3dpose_pose_rules.py`, lists the nodes and
  holds no rule yet: the poses that should drive a pin are still to be
  chosen.
- 2026-11-23: The pose model in the window on the rig, with the trigger
  board untouched (`1fb18bd`). The tracker started in 0.9 s from its cached
  engine, and five cameras at 10 Hz took 4.0 to 4.7 ms a frame (median) in
  the preview. The same run found the zone editor's status line reading
  "not running" while the tracker ran, which `1fb18bd` fixes. The arena was
  empty, and cam1, cam2 and cam4 each took a dark screw head or knob on
  equipment for a mouse in every frame, at confidences of 0.37 to 0.71.
  Those are the centroid model's detections too, so they predate the pose
  model. A zone drawn over one of them would turn on with no mouse there.

---

## 23. Zone blocks that share a pin (1 December 2026)

- 2026-12-01: One laser with other settings in each zone (`49fd6a8`). Isaac
  drew three rectangles side by side on cam5 and gave each zone its own
  block on pin 53, at 20, 10 and 30 Hz with 2 ms pulses. Apply refused it,
  as two chains on one pin. Lifting the refusal alone would not have done. A
  zone stays on for five tracked frames after the mouse leaves, half a
  second at 10 Hz. So as a mouse crosses into the next zone, both zones are
  on for about 0.3 s. Both chains would then pulse pin 53, about 30 Hz
  between them, and one chain's falling edge could cut the other's pulse
  short.
- 2026-12-01: The sketch now gives a shared pin to the zone entered last of
  those that hold an animal (in `49fd6a8`). `zoneByte()` numbers each zone's
  entries, and the other zone blocks on the pin yield as if their zone were
  out. Taking the pin over, a block waits while another chain holds it HIGH,
  or while the pin's last rise by another chain is younger than its own
  period. A block's end writes the pin LOW only from the chain that holds it
  HIGH. Chains may share a pin only this way. Every block that drives it
  follows a zone, and each zone on it belongs to one chain. The 28 sketches
  that compile on master, the rig's seven saved paradigms among them, keep
  their text byte for byte. The three-zone sketch compiles for the Mega in
  7,668 bytes of flash and 560 of RAM, against 7,020 and 542 with the zones
  on three pins.
- 2026-12-01: The firmware had been checked by its text only (for
  `49fd6a8`). The new local-only test_sketch_host.py builds a generated
  sketch for this computer with zig's C++, against a stand-in for the
  Arduino API with a simulated clock, and records every edge on the pin. A
  mouse walking from A to B to C and back to B pulsed each stretch at its
  own zone's rate. Every pulse lasted 2.00 to 2.01 ms, and no two rises came
  closer than the period of the zone holding the pin. Through each overlap
  only the newer zone pulsed.
- 2026-12-01: Ties decide the trace's pulse count (in `49fd6a8`). A zone
  event at the instant the old owner's pulse was due: the board fired that
  pulse first, and the new owner then waited a full period after it. A train
  is anchored at its last poll before the instant that set its phase, so its
  rises fall a poll early. Zone events and rises both sit on the 10 ms
  trigger grid, so this is about one hand-over in five at 20 Hz. Block ends
  tie too. The board counts block lengths in millis() from the paradigm's
  start, up to 1 ms ahead of the trigger clock where it reads zone bytes. A
  train phased by a block's start fired a 60 µs pulse at its block's end,
  and one phased by a zone event did not. The model now orders both ties as
  the board does. Over seven scenarios it matches the board's pulse count,
  with the board's millisecond clock at 30, 200, 500 and 900 µs from the
  trigger clock.
- 2026-12-01: A review of the branch before its first rig run (in
  `49fd6a8`). The hand-over wait first read each chain's own last rise. A
  chain whose block had ended was skipped, so with zone B's chain over at
  3.025 s, zone A fired 25 ms after B's last pulse. A rise on pin 52 counted
  for pin 53, and delayed a 1/3 Hz pulse by 0.95 s. The sketch now keeps the
  last rise per shared pin. The trace had pulsed at a block's end where the
  board moved on first. The Expected stimulation panel counted entries when
  the window's zone turned on, so after a watchdog lapse it lit the wrong
  block. It now counts the bytes that turn a zone on at the board. Left as
  found: on a pin no other chain shares, ZoneModel misses a pulse due at the
  instant its zone turns off (board 21 pulses, model 20).
- 2026-12-01: What sharing leaves (`49fd6a8`). Two animals in two zones on
  one pin leave the older zone without pulses until the newer one empties.
  After a watchdog lapse the window resends the zones in name order, so the
  pin goes to the occupied zone whose letter comes last. Not yet run on the
  rig.

---

## 24. The stim trace on long closed-loop recordings (9 December 2026)

- 2026-12-09: "Finishing..." after a long closed-loop recording (`04423e2`).
  After Stop the window sat on it for about 4 s after a 10-minute recording,
  62 s after 38 minutes and 145 s after 50 minutes (130 to 161 s on
  12-07). The time grew with the square of the length. The log's finalize
  lines put it in `stim_trace.csv`, not the encode. A profile of
  `write_trace` on a copy of a 50-minute recording (about 300,000 frames)
  took 242 s, 220 s of them in numpy converting lists to arrays.
  `np.searchsorted` was called once per frame on Python lists: ZoneModel's
  interval starts and cached rises, and SharedPinModel's owned spans and
  pulse rises. Each call copied the whole list into a new array. The tables
  are now arrays, built once. The trace is byte for byte the same. The three
  closed-loop recordings of 12-09 match the app's own `stim_trace.csv`, in
  3.7 to 4.0 s each. The 23 shared-pin recordings of 12-01 match master's,
  in 1.2 to 1.4 s instead of 11 to 14 s. The local-only
  `test_closed_loop.py` test 6d fails when any searchsorted on the trace's
  per-frame path is given a list.

---

## 25. Calibration at 60 fps (9 December 2026)

- 2026-12-09: The reference rig calibrates at 60 fps instead of 30
  (`d72d7a3`). Isaac asked for it so that the coverage display's pair edges
  would fill faster. The 5 ms calibration exposure stays under the new
  ceiling of 10.6 ms. The display counts detection ticks, not frames, and
  ticks ran at 4.1 to 4.2 a second through the 30 fps calibration of
  11-30. Each tick reads every camera's newest full frame, so a faster
  trigger alone gives no more ticks. It doubles the full-frame copies the
  grab threads make for the display, and the calibration videos' size. The
  first 60 fps calibration's `[hud] coverage ticks/s` lines and its time to
  READY decide whether to keep it. Not yet run on the rig.

---

## 26. Standing dead ends (index)

Everything already tried or ruled out, so nobody spends a rig day on it again:

- TensorRT fp32 for the rig's top-down pose model on the RTX 5080 (its first
  frame stops with CUDA error 716, section 22). It runs in fp16.
- One tracker call for all the zone cameras, or a CUDA graph for it (no gain
  for the centroid model at full frame, section 21).
- Bigger `kick_max_lag` (1000 starved capture, 24% loss).
- `trigger_rate_limit: 0` (8-15% loss in transmission).
- `dtr=False` to suppress the serial reset (zero triggers).
- A pulldown on the PSU-III MOD line (internal pullup too stiff).
- Wall-clock timing of a GIL-releasing call (measures re-acquisition wait as
  work).
- Physical network triage on the strength of resend counts (resends are
  recovered).
- Confining RSS to the E-cores (regression).
- Pinning encoders to the P-cores (regression).
- One encoder per E-core (321 frames behind).
- Widening the block-rate tolerance to 1% (lands on the 1-in-100 skip).
- A separate `_board_has_paradigm` flag (derive it from `_sketch_for` and
  `_session_stim_ino`, because a parallel flag drifts from the sketch on the
  board).
- Unanchoring `/_*.py` in `.gitignore` (a bare `_*.py` also matches
  `__init__.py`).
- Chasing the laggard by camera temperature (the hottest camera had the least
  lag on 09-10, and no laggard appeared at the same temperature on 09-19).
- A host synchronize of the encoder's CUDA stream per frame (drains NVENC, spins
  a core).
- Writing `BsliDeviceTemperatureOverwrite*` (defeats the camera's shutdown).
- A shorter switch interval against the encoders' GIL hold (a C call holding
  the GIL cannot be preempted).
- Free-threaded CPython while pypylon, PyNvVideoCodec, PyQt5 and OpenCV ship no
  free-threaded wheels.
- Reading RSS unelevated (wrong values).
- Validating a fix without driving the real GUI through repeated acquisitions.
- Patching the FLIR witness edge case by edge case.
- Re-judging the lens-fit views with every view re-admitted each round (it
  cycles between two fits).
- Starting a poor few-view pair's stereo fit from its PnP-medoid pose (made
  both such pairs worse).
- A lens fit on every view within the cut (minutes per camera).
- A final lens fit from one start only (either start can settle on a wrong
  focal length).
- Passing the NVENC quantiser as `qp` (the library ignores it and takes
  `constqp`).
- Scoring video quality through a range conversion.
- A generic sparse least-squares solver for the calibration's joint
  refinement (inexact steps: ten times slower and not converged).
- Lowering the solve's priority to keep the preview's cameras (the receive
  DPCs that lose their packets preempt every thread).
- Grading a calibration's pairs by a two-view triangulation (blind to a
  camera moved along the pair's baseline).
- Raising `calibration_min_connectivity` on a graph counted by markers
  (the cut's marker co-detections were views the solve could not pair).
- Counting a pair by the markers its two views share (no corners in common
  in ticks with 6 or more shared markers).
- Feeding the 14t detector's three-channel input live (it needs a frame 10
  triggers ahead and a background from the whole recording).
- The homecage model on the backlit cam5 floor (missed the free mouse).
