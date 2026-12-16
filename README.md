# Smart Media Organizer

**Version 0.9 · Windows desktop · Python · Local-first**

Smart Media Organizer helps organize large personal photo and video archives without uploading media to a cloud service. It provides a sequence of focused, reviewable tools: inventory, folder flattening, separation by media type, duplicate detection, photo similarity, document candidates, and optional local face grouping.

> **Important:** Back up your archive. Review every move and quarantine plan before approving it. Similarity and face matches are suggestions, not proof that images are interchangeable. This project is an early release; the automated processing tests do not replace testing the Windows GUI and the real face models with your own archive.

## Features

| Tool | What it does |
| --- | --- |
| Media inventory | Recursively scans folders; optional EXIF and SHA-256 duplicate analysis. |
| Flattening | Moves photos and videos into one folder on the same volume, resolving filename collisions without overwriting files. |
| Media separation | Creates separate `FOTOGRAFLAR` and `VIDEOLAR` folders. |
| Video duplicate review | Groups same-size candidates, samples content, and verifies exact duplicates with SHA-256 before quarantine. |
| Photo similarity | Uses pHash and dHash, resolution and relative sharpness; compares related bursts/scenes using filename sequence or EXIF time plus color and composition. |
| Document and screenshot candidates | Finds likely document images using names and page/text-layout heuristics, and screenshot candidates using naming patterns. |
| Local face grouping | Optional YuNet/SFace models suggest person clusters; manually assign names and create per-person folders. |
| Recovery | Quarantine operations use local recovery records. Video duplicates can be permanently removed only after an additional verification and explicit confirmation. |

## Windows portable edition (64-bit)

The Windows Portable Build workflow produces a self-contained executable with Python, Pillow, NumPy, OpenCV and Tkinter included. Download the latest successful **SmartMediaOrganizer-v0.9-Windows-x64** artifact from [Actions](https://github.com/Webstan/SmartMediaOrganizer/actions/workflows/windows-build.yml) while signed in to GitHub. Extract the ZIP and double-click `SmartMediaOrganizer.exe`. All tools open from the main window. You do not need to install Python. Keep the included license and checksum files with the distribution.

For face grouping, open **Kişiler / yüzler** and click **Yüz modellerini hazırla** once. About 39 MB of verified model files are downloaded locally; no photos are uploaded. If the models are already installed in the local app data directory, they are reused. The executable is not code-signed; Windows may show an unknown-publisher warning. Only use a package from this repository and check the included SHA-256 checksum. Administrator privileges are not required.

This is a test build until it has been exercised with a small backed-up Windows archive. The app stores indexes and downloaded models in local app data, not inside the executable. Do not run on your only copy of an archive.

## Getting started from Python source on Windows

1. Download this repository as a ZIP (Code → Download ZIP) and extract it.
2. Install Python 3.10 or newer with Tkinter.
3. Run the applicable batch file from the extracted folder.

| Batch file | Tool |
| --- | --- |
| `BASLAT.bat` | Main inventory and screenshot review |
| `DUZLESTIR.bat` | Flatten media into one folder |
| `AYIR.bat` | Separate photos and videos |
| `VIDEO_KOPYA.bat` | Find and review exact video duplicates |
| `FOTO_BENZER.bat` | Find exact/near photo copies and document candidates |
| `PILLOW_KUR.bat` | Install optional photo-analysis dependencies |
| `YUZ_KUR.bat` | Install face-analysis dependencies and verified model files |
| `YUZ_KISILER.bat` | Review face clusters, name people, create folders |

For photo analysis, install dependencies with `PILLOW_KUR.bat` or:

```sh
python -m pip install -r requirements.txt
```

Face grouping needs the extra OpenCV dependency and official model files. Run `YUZ_KUR.bat` for the one-time setup. Models are downloaded only during installation, checked against expected SHA-256 hashes, and stored locally. The program itself does not upload photos.

## Recommended workflow

1. **Back up** the source archive.
2. Run the flattening tool, preview the plan and explicitly approve the move.
3. Run media separation.
4. Review exact duplicates and quarantine redundant copies.
5. For near-duplicate photos, select **Seri/Sahne** (burst/scene) or another sensitivity setting. Compare candidates visually before marking them.
6. Review **Belge adayları** (document candidates) and screenshot candidates separately.
7. Optionally scan faces, verify groups manually and assign names before generating person folders.

New image features in version 0.8 require a one-time refresh of the existing photo feature cache. Subsequent scans reuse valid local cache entries.

## Privacy and safety

- Original media is not transmitted to external services. Optional first-time dependency and model setup requires internet access.
- Local databases can contain private file paths, image summaries, face embeddings and manually assigned names. Do not share them.
- Face grouping is probabilistic and may confuse different people or split the same person into multiple groups; manual review is required.
- Person folders can use same-volume hardlinks, which share the original file data, or independent copies. Editing through a hardlink may change the original.
- Quarantine is reversible while its files and recovery records are retained. Permanent deletion cannot be undone by this program.
- Screenshot/document detection is heuristic. Version 0.8 does not use OCR for documents.
- Model downloads and third-party packages retain their upstream licenses. Model files are **not** distributed in this repository.

## Tests

Run the processing tests using temporary synthetic files:

```sh
python test_scanner.py
python test_duzlestir.py
python test_ayir.py
python test_video_kopya.py
python test_foto_benzer.py
python test_yuz_kisiler.py
python test_sahne_belge.py
python test_portable.py
```

The tests cover file operations, no-overwrite rules, recovery, exact matches, synthetic image similarity, sample face embeddings and folder export. Live Windows UI and real face-model inference are not covered by those tests.

## Documentation and license

- [Türkçe kullanım kılavuzu](OKU_BENI.txt)
- [Changelog](CHANGELOG.md)
- [MIT License](LICENSE) — project source code
- [OpenCV face models](https://github.com/opencv/opencv_zoo) — upstream model sources and licenses

Please report reproducible bugs without attaching personal photos, sensitive documents, local databases, or private file paths.
