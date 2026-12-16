# Showrunner Premiere Export

A [WanGP](https://github.com/deepbeepmeep/WanGP) extension that exports Showrunner edits as native Adobe Premiere Pro project files.

## Features

- Adds Premiere export controls to Showrunner's Timeline and Deliver views.
- Generates native gzip-compressed `.prproj` projects with a sequence, media objects, and organized bins.
- Offers a standalone project or a ZIP containing the project and copies of the referenced media.
- Supports sequence frame rate selection, optional unused takes and bin media, overlays, extra audio, and subtitles.
- Retains legacy XMEML XML and XML bundle export through the API for existing workflows.

## Installation

Install this repository as `WanGP/plugins/Showrunner-Premiere`, enable **Showrunner Premiere Export** in WanGP's Apps & PlugIn Manager, and restart WanGP.

## Exporting

1. In Showrunner's Timeline or Deliver view, choose **Premiere** / **Export Premiere Pro Project…**.
2. Select **Project (.prproj)** to export a direct project, or **Project + media (.zip)** for an archive containing the project and referenced files.
3. Open the `.prproj` directly in Premiere Pro. For a ZIP, extract the archive first; if Premiere reports offline media, use Link Media and select the extracted `media` folder.

The standalone project references the server's media paths. Use the path remap fields when Premiere runs on a machine where those paths differ. The ZIP option includes copies of the media and is intended for transfer.

The native generator currently maps clip placement, playback speed, media, bins, and upper-track overlay images. Transition effects, opacity/motion keyframes, audio gain automation, and marker metadata are not yet represented in the native `.prproj` structure.

## Development

Run the repository's test suite with:

```bash
python3 -m unittest discover -s tests -v
```

When running tests from a separate checkout, set `SHOWRUNNER_WANGP_ROOT` to the WanGP application root so the tests can import Showrunner's modules.

The generator writes Premiere's compressed `PremiereData` project structure. Confirming compatibility by opening the result in Adobe Premiere Pro requires Premiere Pro itself.

## License

This project is licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the full text.

## References

- [py_premiere Quick Start](https://pouf.github.io/py-premiere/quickstart/) and [project API](https://pouf.github.io/py-premiere/api/project/) — independent `.prproj` parser and project-structure validation used during development.
- [Adobe Premiere Pro project-file format notes](https://github.com/ArnoXiang/PyPremiere_L10n_Tools/blob/main/Adobe_Premiere_Pro_Project_File_Format.md) — secondary gzip/XML format research. Its documented gzip OS byte differs from the supplied real Premiere sample; this exporter follows the sample's observed header byte.

