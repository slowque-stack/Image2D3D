# Image2D3D

Turn ordinary 2D pictures into 3D pictures on Windows, using the CPU only: no graphics card needed.

![The Image2D3D window: a portrait picture previewed on its 16:9 canvas, with the batch list and settings](docs/main-window.png)

*A 1200 × 1800 portrait in the preview, shown on the 16:9 canvas it will be converted on, with the
output size set to 1920 × 1080.*

## Download

**[Download the latest release](https://github.com/slowque-stack/Image2D3D/releases/latest)**:
get the `Image2D3D-…-win64.zip` file, unzip it and run `Image2D3D.exe`. There is nothing to
install; keep the other files next to the exe.

## Using it

1. **Add pictures to the batch list:** drop pictures or whole folders on the window or on
   `Image2D3D.exe`, click the preview area, or use **Add pictures…** / **Add folder…**. With
   **Include subfolders** on, a folder brings in the pictures of all its subfolders too. Pictures
   already in the list are skipped. **Remove** (or Delete) takes out the selected rows; **Clear**
   empties the list. Click a row to preview it.

   Dropping on the **preview** instead starts over: it asks whether to clear the list first, then
   add what you dropped. **No** adds to the list as usual; **Cancel** does nothing.

   <img src="docs/drop-on-preview.png" width="480" alt="Clear the conversion list (4 pictures) and start over with what you dropped? Yes / No / Cancel">

2. **Choose the settings.**
3. **Convert:** press the Convert button (or Enter) to convert every picture in the list. It first
   shows where the 3D pictures will be saved, and at what size: **Yes** converts, **No** lets you choose another output
   folder, **Cancel** stops. Each row shows Waiting, Converting…, Done (with the file it saved) or
   Failed (with the reason). A picture that fails doesn't stop the rest.

   <img src="docs/convert-confirm.png" width="380" alt="Convert 4 pictures and save the 3D pictures to P:\Photos\3D, size 1920 × 1080 (16:9 canvas)? Yes / No / Cancel">

### Where the 3D pictures go

| Added as | **Output folder** unticked | **Output folder** ticked |
|---|---|---|
| A folder (e.g. `D:\Photos`) | `D:\Photos\3D\`, with its subfolders mirrored: `D:\Photos\Day 2\beach.jpg` → `D:\Photos\3D\Day 2\beach_SBS.jpg` | That folder, with the subfolders mirrored |
| Single pictures | Next to each picture | That folder |

When a folder is scanned, its `3D` folders and files that already carry an output tag are skipped,
so earlier results are never converted again.

### Converting again

To try other settings, change them and press Convert again. Each run writes new files
(`beach_SBS.jpg`, then `beach_SBS (2).jpg`, …), so earlier results are kept. Converting again is
fast: depth maps are kept in memory (up to 1.5 GB of pictures), so only the 3D views are
rebuilt. With the Large model that's about 0.5 s per picture instead of 6 s. Changing the depth
model makes new depth maps.

## How it works

1. An AI model, **Depth Anything V2**, estimates how far away each pixel is.
2. Two eye views are synthesized from the picture and its depth. Each output pixel takes the
   nearest surface that lands there, and the gaps that open behind foreground edges are filled
   from the background side, so edges don't smear.
3. The two views are saved in the 3D layout you pick.

## Settings

| Setting | Choices |
|---|---|
| 3D format | Side-by-side (full or half width), side-by-side crossed (R \| L), top-bottom (full or half height), anaglyph red-cyan, image \| depth map |
| Swap eyes | Exchanges the two views: right view on the left (side-by-side), on top (top-bottom), stored first (MPO), or cyan-red instead of red-cyan (anaglyph). The checkbox label says which, for the format chosen. Not used by image \| depth map |
| Canvas | **Fit on a 16:9 canvas** (on by default): a picture that isn't 16:9 is centred on a black 16:9 canvas sized from its longest side (e.g. a 1000 × 2000 portrait goes on a 3556 × 2000 canvas), so nothing is cropped or scaled and the 3D fills a 16:9 display correctly. The bars sit at the far depth, and the preview shows the picture on its canvas. Turn it off to keep the picture's own shape |
| Output size | Tick **Resize to** (off by default) to set the width × height in pixels of the 2D picture the 3D views are made from (its 16:9 canvas, with Canvas on). Type the width **or** the height; the other box follows: from 16:9 with Canvas on (1920 → 1080), or from each picture's own shape with it off. Pictures are scaled up or down to fit; the canvas bars stay sharp. With **Resize to** off, each picture keeps its own size; the boxes keep their numbers for next time. In half-width side-by-side and half-height top-bottom the file is this size (1920 × 1080 for a 3D TV); in full side-by-side it is twice as wide, in full top-bottom twice as high |
| Save as | JPG, PNG, BMP, or MPO stereo photo (an MPO holds the left and right pictures themselves, so the 3D format doesn't apply) |
| Depth model | **Small**: about 1.5 s per picture, bundled. **Large**: finer detail (plants, thin objects), about 6 s per picture, downloaded (1.3 GB) the first time you choose it |
| 3D strength | Total left/right shift, in % of the picture width (default 3) |
| Pop-out | How much of the scene comes out of the screen: 0% keeps everything behind the screen, 100% brings everything in front |
| Save to | Tick **Output folder** to save into one folder you choose (**Change…** picks it, and picking one ticks the box). Unticked (the default), the 3D pictures go next to each input picture, and a dropped folder's go into its `3D` subfolder (see above). The chosen folder is remembered while the box is unticked |

Output files are named after the source with a tag, e.g. `beach_SBS.jpg`, `beach_anaglyph.png`,
`beach_3D.mpo`. Existing files are never overwritten: a number is added instead.

Settings are kept in `%LOCALAPPDATA%\Image2D3D\settings.json`.

## Status

The Status panel shows what the app is doing while it converts:

- **Status light:** grey when idle, blinking blue while working, green when everything
  succeeded, red if any picture failed.
- **What's happening:** which picture (e.g. "Converting 2 of 5: beach.jpg") and its current
  step: reading, estimating depth, building the left and right views, or saving.
- **Two gauges:** one for this picture, one for all pictures, plus the overall percentage and
  the time left.
- **Summary:** when a batch ends, how many pictures were converted and how long it took. If any
  failed, the panel shows the count and the last error. Other pictures keep converting; no
  error dialogs interrupt a batch.
- **Taskbar:** the same progress shows on the app's taskbar button, so you can follow it with
  the window minimized.

Depth estimation is a single step with no progress of its own, so the gauges move on time
estimates. These start from typical CPU timings and adjust to your PC after each picture.

## Requirements

Windows 10 or 11, 64-bit. The app peaks at about 0.5 GB of RAM with Small and about 2 GB with
Large (measured on a 2048×1365 picture), so 4 GB machines are fine.

## Building

```powershell
.\build.ps1
```

The script creates `.venv` (Python 3.12), downloads the Small model into `models\` if it's missing, and
builds the portable folder `dist\Image2D3D\`. To share the app, zip that folder.

Running from source:

```powershell
.venv\Scripts\python app.py
```

## Licenses

Image2D3D is MIT-licensed. Depth Anything V2 Small is Apache-2.0. **Depth Anything V2 Large is
CC-BY-NC-4.0: non-commercial use only.** It is not bundled; the app downloads it only when you
choose it. See [THIRD_PARTY.md](THIRD_PARTY.md).
