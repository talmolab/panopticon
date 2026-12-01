# Closed-loop stimulation

Previous: [CPU_ENCODE.md](CPU_ENCODE.md). Next: [INTERNALS.md](INTERNALS.md), for maintainers.

A closed loop makes a stimulation block pulse only while an animal is in a zone you draw on a camera. That's how you run real-time place preference with optogenetics. Panopticon tracks the animals live with a SLEAP model, decides several times a second whether each zone holds one, and tells the trigger board. The board then runs or holds each zone block's pulses. With a SLEAP pose model, a zone can wait for a pose too: a few lines of Python, a [pose rule](#6-pose-rules), decide which animals count.

Here it is on our rig. A mouse moves through five zones, each drawn on its own camera, and the lime marks are where the tracker found it, live, 10 times a second. Zone C, on cam4, drives pin 53, and the close-up at the bottom right shows the IR LED on that pin lighting while the mouse is in zone C:

![A mouse tracked live on five cameras: zone C on cam4 fills while the mouse is in it, and the IR LED on pin 53 lights with it](images/closed_loop_demo.gif)

The whole 150 s recording is in [closed_loop_demo.mp4](images/closed_loop_demo.mp4). Its blocks run for the first 50 s. After that the zones still fill as the mouse comes and goes, but the pin stays low.

This page is for setting it up on your rig, and above all for bringing your own SLEAP model. [Closed-loop stimulation](WORKFLOW.md#closed-loop-stimulation) in the workflow walks through a session once it's set up.

Here's the whole path, from a camera's frame to a pulse on the stimulation pin. The recording goes on as always along the top row, because the tracker only reads copies of the frames:

![How a zone turns a pulse on: a copy of each zone camera's frame goes to the tracker process, Panopticon's zone logic decides whether an animal is in each zone, and one byte per zone over USB serial tells the trigger board's sketch when to pulse the zone block's stimulation pin](images/closed_loop_flow.png)

---

## What's new

If you've used Panopticon's stimulation editor before, this is what closed loop adds:

- **In zone** in the stimulation editor. Tick it and press **Create Block**, and the zone editor opens for you to draw or pick the block's zone. The block's header then reads `zone A`, and a double click on it opens its zone.
- **The zone editor** shows every camera live. Click one to draw on it with **Polygon**, **Rectangle** and **Ellipse**. **Select** moves and resizes shapes, and **Copy**, **Paste** and **Delete** work on them. A zone is a set of shapes on one camera, named by a letter from A to P. **New zone** adds another, and two zones can share a camera. The mice the tracker finds are marked with lime circles.
- **Zones**, in the stimulation editor, opens the zone editor without creating a block. **Save** and **Load** keep the zones with the blocks.
- **Apply** builds a sketch that holds each zone block's pin low until the window reports an animal in its zone. A paradigm without zone blocks compiles exactly as before, so no board is reflashed for it.
- **The live preview** outlines the applied zones on their cameras, each in its own colour, and fills a zone while an animal is in it.
- **The Expected stimulation panel** says, for each zone block, whether an animal is in its zone, and lights the block only then. Each block in the panel shows its pin and parameters.
- **Record** refuses to start a paradigm with zone blocks until every zone has shapes on an open camera and the tracker is running. [The refusals](WORKFLOW.md#closed-loop-stimulation) are listed in the workflow.
- **New files** in each closed-loop recording: `closed_loop.csv` (the animals found in every tracked frame) and `closed_loop.json` (the settings, the zones and each zone's changes). `stim_trace.csv` gains a `zone_<letter>_in` column per zone.
- **A new profile block**, [`closed_loop`](CONFIGURATION.md#closed-loop-the-closed_loop-block), names the tracker and its model.
- **Pose models and pose rules.** The tracker also runs a SLEAP top-down pose model, and the zone editor's **Counts when** picks each zone's rule: the body centre in the zone (the default), the nose in the zone, or a rule of your own ([Pose rules](#6-pose-rules)). With a pose model, each closed-loop recording also writes `closed_loop_poses.npz`, every animal's keypoints.

---

## What you need

- **An NVIDIA GPU.** The model runs on it with ONNX Runtime. On our rig, an RTX 5080 that also encodes nine cameras, a centroid model takes about 8 ms a frame while recording, or 2.4 ms with [`runtime: tensorrt`](CONFIGURATION.md#closed_loopruntime) in `fp16`. Our pose model takes about twice as long as our centroid model.
- **Panopticon's trigger board** (`trigger_source: board`). The zones reach the stimulation through the board's sketch, so a profile on an external trigger source can't use them.
- **A tracker.** Either a SLEAP model for your cameras ([Bring your own SLEAP model](#2-bring-your-own-sleap-model)), a centroid model or a top-down pose model for pose rules, or the threshold tracker, which needs no model and finds dark animals on a bright floor ([`tracker`](CONFIGURATION.md#closed_looptracker)).
- **A light on the stimulation pin that the cameras can see**, such as an LED, for checking the loop before an animal is stimulated ([Check the loop with a light](#4-check-the-loop-with-a-light)).

---

## 1. Set up the tracker's Python

The tracker runs in a Python environment of its own, so its GPU libraries stay out of Panopticon's. You'll do this once per computer. In PowerShell:

```powershell
uv venv C:\tracker-env --python 3.12
uv pip install --python C:\tracker-env\Scripts\python.exe "onnxruntime-gpu[cuda,cudnn]" numpy opencv-python-headless
```

The `[cuda,cudnn]` extra brings the CUDA libraries with it, so you don't install CUDA yourself. The folder can be anywhere: the profile names it in [step 3](#3-point-the-profile-at-it).

For the faster [`runtime: tensorrt`](CONFIGURATION.md#closed_loopruntime), add TensorRT to the same environment. It has to be the major version your `onnxruntime-gpu` was built against: onnxruntime-gpu 1.32 needs TensorRT 10, so:

```powershell
uv pip install --python C:\tracker-env\Scripts\python.exe "tensorrt-cu13<11"
```

That's about 3 GB. If the versions don't match, the tracker refuses to start and the zone editor's status line says that ONNX Runtime could not load its TensorRT provider.

---

## 2. Bring your own SLEAP model

Panopticon runs a SLEAP centroid model, or a top-down pose model (a centroid model and a centered-instance model exported together), that meets the requirements below. Our rig uses a top-down model trained on all nine of its cameras, and you'll want one trained on yours. Start with a centroid model: it's all place preference needs, and the pose model's centroids are the same.

### What the model must be

- **A centroid model, or a top-down pair**, from [sleap-nn](https://nn.sleap.ai/). The zones test where each animal is, its centroid, and a top-down model's keypoints are what [pose rules](#6-pose-rules) read. A bottom-up or single-instance model doesn't work, so train a centroid model next to it, and a centered-instance model too for poses.
- **Trained on frames like the live ones**: your cameras' raw frames, as one gray channel. Set `ensure_grayscale: true` in the training config, so the model takes `in_channels` 1. Panopticon has only the frame it's tracking, so a model whose input stacks a background, a later frame or a motion channel can't run live.
- **Trained at your cameras' full frame size.** Panopticon feeds each whole frame, padded at the bottom and right to a multiple of 32 pixels: a 1920x1200 camera feeds 1920x1216. Our export takes any size, but if your sleap-nn version fixes the size at export, it must be that padded size.
- **Anchored on the body.** The centroid is the point the zones test, so choose an anchor that stays on the animal's body. We added a `body_center` node, the mean of the keypoints off the tail. A centroid at the middle of the animal's bounding box swings with the tail and can sit outside the animal.
- **Trained on every camera you'll draw zones on.** One model can serve them all. A model trained on the camera above the arena may miss animals in the side views.
- **Able to find every animal**: export it with a maximum number of instances at least the number of animals in the arena.

### Train it

1. **Pick frames** from your recordings, from every camera you'll track, across sessions and animals. Include every coat colour you'll run. On our rig, the model misses white CD1 mice far more often than dark ones, and on three of our cameras it barely sees them.
2. **Label them in SLEAP**, with your anchor node on each animal.
3. **Train a centroid model with sleap-nn**, with the gray, full-size input above. [sleap-nn's documentation](https://nn.sleap.ai/) covers the training config. What we used, for reference: `ensure_grayscale: true`, `max_height: 1200`, `max_width: 1920`, `scale: 0.5`, rotation augmentation over the full circle, and contrast and brightness augmentation. The half scale keeps the model at about 6.5 ms a frame on our GPU.
4. **For poses, train a centered-instance model** on the same labels, with the same anchor and the same gray input. Ours has 25 nodes and takes 384 by 384 pixel crops at full scale.
5. **Score it** on sessions it didn't train on, camera by camera and coat colour by coat colour. Count how often it misses an animal that's there, and how often it marks one that isn't. Those two numbers decide [`min_confidence`](CONFIGURATION.md#closed_loopmin_confidence) and the zone's hysteresis.

### Export it to ONNX

Export the centroid model's folder on its own, not as a centroid and centered-instance pair:

```
sleap-nn export models/my_centroid -o exports/my_centroid --format onnx --max-instances 6 --input-height 1216 --input-width 1920
```

That writes `model.onnx` and `export_metadata.json` into `exports/my_centroid`. Keep the two together. Set `--input-height` and `--input-width` to your frame's size padded to a multiple of 32, so the graph is traced at the size Panopticon feeds it. We export with sleap-nn 0.3.5. Run `sleap-nn export --help` to check the flags for your version.

A 0.3.5 export drops every confidence peak at or below its `--peak-threshold`, 0.2 by default, so those never reach Panopticon or `closed_loop.csv`. Export with a lower threshold if you want to try a [`min_confidence`](CONFIGURATION.md#closed_loopmin_confidence) below 0.2. Use 0.3.5 or later for `precision: fp16`. Its export keeps a peak that is a flat top of equal pixels, which half precision makes common, and the 0.1.0 export dropped it.

For a pose model, export the two folders together, the centroid model first:

```
sleap-nn export models/my_centroid models/my_centered_instance -o exports/my_topdown --format onnx --max-instances 6 --input-height 1216 --input-width 1920 --crop-size 384
```

Set `--crop-size` to the crop your centered-instance model was trained on. That bundles both models into one `model.onnx`, which crops around each centroid itself. Its `export_metadata.json` names the nodes, which is how a pose rule finds the nose, so keep the two together here too.

Ship the `.onnx`, never a TensorRT engine. An engine runs only on the GPU type and the TensorRT version that built it. With [`runtime: tensorrt`](CONFIGURATION.md#closed_loopruntime), Panopticon builds the engine from the `.onnx` on the rig's own GPU the first time the tracker starts, and keeps it for later starts.

### Check the file

Before you point Panopticon at the model, check it with the tracker's Python:

```powershell
C:\tracker-env\Scripts\python.exe -c "import onnxruntime as ort; s = ort.InferenceSession(r'C:\models\my_centroid\model.onnx'); print([(i.name, i.shape, i.type) for i in s.get_inputs()]); print([o.name for o in s.get_outputs()])"
```

You want:

- one input, of shape `[batch, 1, height, width]`, where the 1 is the gray channel. Ours prints the words `batch`, `height` and `width`, because it takes any size. If yours prints numbers for the height and width, they must be your frame's, padded to a multiple of 32;
- an input type of `tensor(uint8)`: Panopticon feeds the camera's 8-bit pixels as they are, and the export scales them itself;
- outputs that include `centroids` and `centroid_vals`, and for a pose model `peaks` and `peak_vals` too.

Ours prints `[('image', ['batch', 1, 'height', 'width'], 'tensor(uint8)')]` and `['centroids', 'centroid_vals', 'peaks', 'peak_vals', 'instance_valid']`. A centroid model prints the same without `peaks` and `peak_vals`. Panopticon refuses a model with another number of channels, or without `centroids` and `centroid_vals`. A model that wants another input size or type fails as the tracker starts, since the tracker runs one frame through it first. Either way, the zone editor's status line shows why.

### Point the profile at it

Copy the export folder to the rig computer, and name the model and the tracker's Python in your profile's [`closed_loop`](CONFIGURATION.md#closed-loop-the-closed_loop-block) block, as in [step 3](#3-point-the-profile-at-it).

### Check it on your rig

1. Open the stimulation editor's **Zones**, and click a camera. The status line reads, for example, `Tracker running · cam5 tracked 10.0 times a second, 6.5 ms a frame, 2 mice`.

    ![cam5's page in the zone editor, with the tracker's status line along the bottom](images/zone_editor_draw.png)
2. With animals in the arena, watch each camera you'll draw zones on for a minute. Every animal should carry a lime circle, and nothing else should. If something that isn't an animal is marked, raise [`min_confidence`](CONFIGURATION.md#closed_loopmin_confidence). If animals go unmarked, lower it, or train the model on more frames from that camera.
3. Keep hands out of a zone while an animal is stimulated: a model can take a hand for an animal. Ours does.
4. Record a session with zones, and score it afterwards. `closed_loop.csv` keeps every detection the model returns with its confidence, as `x:y:confidence`, so you can check another threshold above the model's own without recording again.

---

## 3. Point the profile at it

Add a `closed_loop` block to your profile, with the model and the tracker's Python:

```yaml
closed_loop:
  model: C:/models/my_centroid/model.onnx
  python: C:/tracker-env/Scripts/python.exe
  min_confidence: 0.3
```

A relative `model` path starts at the Panopticon folder. Relaunch Panopticon for the change to take. The tracker starts when you open the zone editor or apply a paradigm with zone blocks, and the log's `tracker ready` line names the providers it runs on. `CUDAExecutionProvider` first means the GPU.

These settings are worth a look once the model works:

| Setting | Default | Change it when |
|---|---|---|
| [`min_confidence`](CONFIGURATION.md#closed_loopmin_confidence) | 0.2 | The tracker marks things that aren't animals (raise it), or misses animals (lower it). Ours is 0.3 |
| [`enter_updates`](CONFIGURATION.md#closed_loopenter_updates) | 2 | A zone turns on for a stray detection. More updates wait longer before turning a zone on |
| [`leave_updates`](CONFIGURATION.md#closed_loopleave_updates) | 3 | A zone flickers off while an animal sits in it, because the model misses it for a frame now and then. Ours is 5 |
| [`rate_hz`](CONFIGURATION.md#closed_looprate_hz) | 10 | You want a faster response, and the GPU has time to spare |
| [`runtime`](CONFIGURATION.md#closed_loopruntime) | `cuda` | You want the tracker about twice as fast: `tensorrt`, with TensorRT installed ([step 1](#1-set-up-the-trackers-python)) |
| [`precision`](CONFIGURATION.md#closed_loopprecision) | `fp32` | With `tensorrt`, `fp16` halves the time again. Check it finds the same animals on your recordings first |
| [`lost_s`](CONFIGURATION.md#closed_looplost_s) | 0.5 | A camera stops being tracked, and you want its zones off sooner or later |
| [`pose_rules`](CONFIGURATION.md#closed_looppose_rules) | none | You've written [pose rules](#6-pose-rules) of your own |

One tracker serves every camera a zone is drawn on, in turn, so its GPU time adds up. A frame's time, times `rate_hz`, times the cameras with zones, has to stay well under a second. While our rig records, the video encoder shares the GPU. Five cameras at 10 Hz took 8 to 10 ms a frame (median) with `cuda`, nearly half a second each second, and 2.4 ms with `tensorrt` in `fp16`, an eighth of a second.

A pose model costs more. On our idle GPU, our top-down model took 3.4 ms a frame in `fp16`, against 1.5 ms for our centroid model, and 17 ms with `cuda`, which is too slow for five cameras. In `fp32`, TensorRT built our pose model but stopped at its first frame with a CUDA error on our RTX 5080, so we run it in `fp16`. It finds the same animals as in `fp32` on `cuda`, with keypoints a median 0 px and at most 4 px apart. If yours fails like that, the zone editor's status line shows the error.

---

## 4. Check the loop with a light

Before you stimulate an animal, check the whole loop with a light the cameras can see.

1. Wire an LED to the stimulation pin where the cameras can see it. Whatever else is on that pin while you test is your lab's to make safe, as for any paradigm ([the stimulation warning](INSTALLATION.md#step-8--flash-the-trigger-firmware)).
2. Draw a zone, make a block on that pin that follows it, and press **Apply**. A pulse width at or above the period (100 ms at 20 Hz) holds the LED on while the zone is on, which is the easiest to see.
3. Record while an animal, or anything your model marks, moves in and out of the zone.
4. Watch the recording. The LED should light only while `zone_<letter>_in` in `stim_trace.csv` reads 1. On our rig it switched 10 to 30 ms after each zone change the window sent.

List the stimulation pin in [`stim_safe_pins`](CONFIGURATION.md#stim_safe_pins), so the sketch drives it low as soon as it starts, before it waits for the host.

---

## 5. How it behaves

- **Any animal counts.** With cagemates in the arena, a cagemate in the zone turns it on, and a pose rule picks by pose, not by animal.
- **Timing.** With the defaults, a zone turns on 0.1 to 0.2 s after an animal enters, and off 0.2 to 0.3 s after it leaves. A pulse already running when a zone turns off still finishes, and an animal that comes straight back never makes the pulses come faster than the block's frequency.
- **A dropped link turns zones off.** The window resends each zone's state 20 times a second. If the updates stop, because the tracker or Panopticon stopped, the board turns the zone off 250 ms later. Stopping the recording turns every zone off too.
- **A block's duration is clock time.** It counts from the block's start, whether or not an animal is in the zone, so a 600 s zone block ends 10 minutes later however long it stimulated. When it ends, the chain moves to its next block, or holds the pin low for the rest of the recording. The tracking goes on, and `closed_loop.csv` keeps logging, until you stop. To stimulate for a whole session, give the zone block a duration at least as long as the recording, or tick **End** on it so the recording stops with it.
- **Several lasers.** Give each laser its own block and zone. A block follows one zone, a zone can serve several blocks, and two zones can share a camera.
- **One laser, different settings in different zones.** Put each zone's block on the laser's pin, each in a chain of its own, such as 20 Hz in zone A and 10 Hz in zone B. Chains can share a pin only this way: every block that drives the pin follows a zone, and each zone on it belongs to one chain. A pause block can sit on the pin too. The pin then follows the zone the animal entered last. As an animal crosses from A into B, zone A stays on a moment longer, and zone B takes the pin as soon as it turns on. The new zone's first pulse waits until a full period of its own block has passed since the pin's last pulse, so a crossing never pulses faster than the block taking over, and never cuts a pulse short. With two animals in two zones, the zone entered last keeps the pin until it empties. After a dropped link (below), the zones come back in letter order, so the pin goes to the occupied zone with the later letter.
- **Zones aren't restored at launch.** The arena can sit a little differently from one session to the next, so **Load** the paradigm's file and check its zones against the live view.

[What a closed-loop recording writes](WORKFLOW.md#closed-loop-stimulation), and what each refusal means, are in the workflow.

---

## 6. Pose rules

A zone turns on while an animal *counts* for it. By default an animal counts while its body centre is in one of the zone's shapes, which is all a centroid model can tell. With a pose model, a zone can ask for more. A **pose rule** is a short Python function that looks at one animal's keypoints and the zone, and says yes or no.

Panopticon comes with two:

- **Body centre in zone**, the default: the centroid is in the zone. Use it for place preference.
- **Nose in zone**: the nose keypoint is in the zone, wherever the body is. It's handy for an interaction zone around an object or another animal's cage.

### Pick a zone's rule

1. Open **Zones** in the stimulation editor and click the zone in the list.
2. Pick its rule under **Counts when**. The note below says what the rule does.
3. Watch the zone's camera for a minute. Each mouse carries its keypoints as small lime dots, and a mouse that counts for the zone gets a second, wider ring in the zone's colour.

The zone list shows each zone's rule unless it's the default, and the rule is saved with the zone in the paradigm's file.

### Write your own

Your own rules go in a Python file that the profile names in [`pose_rules`](CONFIGURATION.md#closed_looppose_rules):

```yaml
closed_loop:
  model: C:/models/my_topdown/model.onnx
  python: C:/tracker-env/Scripts/python.exe
  runtime: tensorrt
  precision: fp16
  pose_rules: profiles/my_pose_rules.py
```

Each rule is a function with the `@pose_rule` decorator. It gets the animal and the zone, and returns `True` when the animal counts:

```python
from gui_app.pose_rules import distance, pose_rule


@pose_rule("Stretched out in zone", nodes=("nose", "tti"))
def stretched_out(animal, zone):
    """Body centre in the zone, and the nose more than 150 px from the
    base of the tail."""
    nose, tail_base = animal.point("nose"), animal.point("tti")
    return (zone.contains(animal.x, animal.y)
            and distance(nose, tail_base) > 150)
```

The name in the decorator is what **Counts when** lists, and the docstring is the note under it. `nodes` names the keypoints the rule reads, so Panopticon can check that the model gives them. Our rig's file, `profiles/3dpose_pose_rules.py`, lists the 25 nodes our model gives and is ready for rules.

Here's what a rule can read:

| Name | What it is |
|---|---|
| `animal.x`, `animal.y`, `animal.confidence` | The centroid, in the camera's full-size pixels with y pointing down, and its confidence |
| `animal.point("nose")` | A keypoint's `(x, y)`, or `None` when the model didn't find it in this frame. `animal.point("nose", 0.5)` gives `None` below that confidence too |
| `animal.keypoints` | Every keypoint found in this frame, as `{name: (x, y, confidence)}` |
| `zone.contains(x, y)` | Whether a point is in one of the zone's shapes |
| `distance(p, q)` | Pixels between two points |
| `angle_deg(a, b, c)` | The angle at `b` between the lines to `a` and to `c`, from 0 to 180 degrees |
| `heading_deg(tail, head)` | The direction from `tail` to `head`, in degrees: 0 points right in the image, 90 down |

The helpers give NaN when a point is missing, and NaN compared with any number is false. So a rule says no when a keypoint it needs isn't there, which is usually what you want: no stimulation on a guess.

A few things to keep in mind:

- **Keep it quick.** A rule runs for every animal in every tracked frame, on the thread that tracks. Well under a millisecond is fine. Anything that waits, on a file or the network, isn't.
- **Holding a pose is already handled.** [`enter_updates`](CONFIGURATION.md#closed_loopenter_updates) and [`leave_updates`](CONFIGURATION.md#closed_loopleave_updates) count tracked frames in a row, so at 10 frames a second, `enter_updates: 5` asks for half a second in the pose before the zone turns on.
- **Edits are picked up at the next check.** Panopticon reads the file again when it changes, so a fixed rule appears the next time you open **Zones**, and **Record** checks the file as it is then. A recording runs the rules it started with.
- **A rule that fails counts that animal out.** If it raises an error, the animal doesn't count in that frame, the log says why, and the recording's `WARNINGS.txt` says how often it happened. A file that doesn't load leaves only the built-in rules, and the note under **Counts when** says why.
- **Record checks every zone's rule.** It refuses a zone whose rule no file defines, or whose rule reads a keypoint the model doesn't give, since that zone would never turn on.

### Try a rule on a recording first

A closed-loop recording made with a pose model keeps every animal's keypoints in `closed_loop_poses.npz`. So before you stimulate with a rule, you can see what it would have done. `read_recording` gives a recording back as the same animals a rule sees. With Panopticon's own Python (`.venv\Scripts\python.exe`), from the Panopticon folder:

```python
from gui_app.pose_rules import available, read_recording

rules, error = available("profiles/my_pose_rules.py")
rule = rules["Stretched out in zone"]
zones, frames = read_recording("data/20261123/m1_m2/m1_m2_recording")
zone = zones["A"]
tracked = [(t, animals) for t, camera, animals in frames
           if camera == zone.camera]
hits = [t for t, animals in tracked
        if any(rule(a, zone) for a in animals if a.confidence >= 0.3)]
print(f"the rule holds in {len(hits)} of {len(tracked)} tracked frames")
```

`frames` holds every detection the model returned, whatever its confidence, so filter on confidence as your [`min_confidence`](CONFIGURATION.md#closed_loopmin_confidence) does. A recording is also the place to tune a number like the 150 px above: look at the frames the rule picks, at those times in the video.
