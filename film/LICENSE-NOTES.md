# Licence notes

Checked on 2026-12-23.

## Remotion 4.0.551: allowed, free of charge

- Sources: <https://raw.githubusercontent.com/remotion-dev/remotion/main/LICENSE.md>,
  <https://www.remotion.dev/docs/license/pricing.md>, <https://www.remotion.dev/docs/telemetry.md>
- "You are eligible to use Remotion for free if you are: an individual, a for-profit organization with up
  to 3 employees, a non-profit or not-for-profit organization, …". The free licence covers using it
  "non-commercially or commercially for the purpose of creating videos and images".
- Remotion is not covered by the licence of this repository. Check that you are eligible before you use it.
- Not allowed: selling, renting, licensing or sublicensing a derivative of Remotion itself.
- Telemetry: per the docs, server-side rendering sends a usage event only when a licence key is set.
  `scripts/render.ts` sets none. Do not add `licenseKey`, not even `"free-license"`, which sends an event.
- The licence says its terms change with Remotion 5.0. Versions here are pinned; check again before upgrading.

## LXGW WenKai v1.530 (霞鹜文楷), Medium: allowed, bundled

- Source: <https://github.com/lxgw/LxgwWenKai/releases/tag/v1.530>, the unmodified release file
  `LXGWWenKai-Medium.ttf`, SHA-256 `f4b8a34d1f838fe411540cb7c97b1c384ac9738a876c4104500bc42508b2312a`
  (matches the digest GitHub publishes for the asset).
- SIL Open Font License 1.1. It may be bundled and used in videos. The licence text must travel with the
  font: [public/fonts/OFL.txt](public/fonts/OFL.txt). The font may not be sold by itself, and modified
  versions are subject to its reserved font names.
