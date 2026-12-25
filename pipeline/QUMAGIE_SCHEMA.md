# QuMagie database, schema `s01`

What was learned from one QuMagie installation. It is not an official description; other versions may differ.

The files are MariaDB **10.11.15** format: `mysql_upgrade_info` and the server log in the
copy both say so. `mariadb:10.11` opens them with no upgrade or recovery step. Schema `s00` is an empty
twin of `s01`.

## Tables the export reads

| Table | What it carries |
|---|---|
| `pictureTable` | One row per still. `iPictureId`, `iDirId`, `cFileName`, `iWidth`, `iHeight`, `Orientation`, `dateTime`, `FacialFlag`, GPS columns |
| `videoTable` | One row per video, including Live Photo motion parts. `iVideoId`, `Duration` (whole seconds), `iWidth`, `iHeight`, `dateTime` |
| `dirTable` | `cFullPath`, starts with `Multimedia/` and ends with `/`. Full path = `cFullPath` + `cFileName` |
| `mediaFaceTable` | One row per face: `FaceId`, `MediaType`, `MediaId`, box `X/Y/Width/Height`, `ClusterId`, `GroupId`, `FrameId` |
| `faceClusterTable` | Automatic people clusters: `ClusterId`, `KeyFaceId` (cover) |
| `pictureImgClassMapping` | Classification tags: `iPictureId`, `ImgClass`, `Score` (always 10000) |
| `pictureImgClass` | Tag names, one column per language |
| `pictureGroupMapping` | Similar groups: `GroupId`, `iPictureId` |
| `pictureGroup` | `GroupType` 1 or 2; the meaning of the two types is not documented |

`iPictureId` and `iVideoId` are separate number ranges.

## How the pieces link

- Face to picture: `mediaFaceTable.MediaId = pictureTable.iPictureId` where `MediaType = 1`. Every row
  is type 1, so there are no video faces.
- Face to thumbnail: `FaceThumb_<FaceId>.jpg`. Every face row has one.
- Face to group: `mediaFaceTable.ClusterId = faceClusterTable.ClusterId`. Every face has a cluster.
- Face box: pixels of the picture as displayed, in the same frame as `iWidth` and `iHeight`.
- Named people would be `faceGroupTable.TagName`, joined through `faceGroupClusterMapping`.

## Values that need care

- `dateTime` is local wall-clock time stored as if it were UTC. Read it as UTC and drop the zone.
- JPEG sizes are stored as displayed. HEIC sizes are stored as on the sensor, so a landscape HEIC with
  `Orientation` 5-8 has to be swapped.
- `FacialFlag = 1` means the face scan ran. HEIC and HEIF files were never scanned.
- `pictureImgClassMapping` can have rows for picture ids that no longer exist. QuMagie re-indexed the
  library and left them behind.

## Empty tables

`faceGroupTable`, `faceGroupClusterMapping`, `faceGroupArchive`, `faceGroupClusterSummary`,
`pictureFaceTable`, `pictureFaceNameTable`, `pictureKeyWordTable`, `placeAddress*`, `placeRegion*`,
`pictureOcr`. So that copy had no people names, no places and no OCR text.

## Not exported, possibly useful later

| Table | Content |
|---|---|
| `faceFeatureTable` | One face embedding per face, model version in `Version` |
| `faceClusterSuggestion` | Pairs of clusters QuMagie thought could be the same person |
| `pictureImgHash` | Image hashes, `sharpness_score`, `exposure_score`, `eye_close` |
| `pictureTable` GPS columns | Coordinates, no place names |
| `pictureColorMapping` | Dominant colours |
| `mediaPick_5_0`, `mediaPick_5_1000` | Cached timeline listings |
