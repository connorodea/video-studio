# Doodle illustrations (VS-15-002)

The doodle kit bundles SVG heads, bodies, props, a marker wobble filter (`ink`), and a soft blur (`glow`).
The illustrator brief describes the palette, layout, and component IDs. The kit, brief, and three test scenes
come from Connor O'Dea's `faceless-factory` prototype at `381b66a`.

Use `video_studio.illustrate.build.compose_scene(fragment)` to combine a scene fragment with the kit on a
1920 × 1080 canvas. Pass `canvas=(1080, 1920)` for portrait artwork. Custom canvases accept positive integer
dimensions up to 3,840 pixels per side and 8,300,000 pixels total. `scene_digest(svg)` returns the SHA-256 of
the composed SVG's UTF-8 bytes for caching.

The sanitizer parses fragments with `defusedxml` and rejects DTDs, entities, processing instructions, and
anything outside the scene's element and attribute allowlists. Inline styles accept a limited set of drawing
and text properties. `<use>` can resolve only to a bundled component ID or an ID defined in the scene.
Filters are limited to `url(#ink)` and `url(#glow)`. The sanitizer rejects external URLs, duplicate IDs,
cyclic references, fragments over 200,000 UTF-8 bytes, and excessive nesting or reference expansion.
Invalid input raises `UnsafeSvgError` before composition.

Every `<use>` adds the referenced subtree's nodes, depth, and drawing costs, including any further
references. The sanitizer caches these costs for kit IDs. Each applied filter counts once per expanded
element instance, including filters in inline styles and on elements inside kit components.

| Per-scene budget | Max in `s001`–`s099` | Max across all 103 local scenes | Limit |
| --- | ---: | ---: | ---: |
| Expanded nodes | 54 | 54 | 50,000 |
| Expanded depth | 9 | 9 | 128 |
| Path commands and numeric operands combined | 311 | 311 | 1,250 |
| Points pairs | 0 | 0 | 256 |
| Transform functions | 17 | 17 | 70 |
| Filtered element instances | 2 | 3 | 12 |

The drawing limits are roughly four times the measured peaks across all 103 scenes. The prototypes
contain no `points` lists, so that limit allows up to 256 coordinate pairs for polylines and polygons.

## Opt in to doodle media

PR 3 adds the `doodle` provider for pre-written scenes. Set `VS_MEDIA_PROVIDER=doodle` and point
`VS_DOODLE_SCENES_FILE` at a deployment-owned UTF-8 JSON object mapping scene IDs to SVG fragments.

```json
{
  "intro": "<rect width=\"1080\" height=\"1920\" fill=\"#f4c19c\"/><use href=\"#head-happy\" x=\"540\" y=\"800\"/>"
}
```

The default provider is `procedural`. With doodle enabled, use the scene ID as a visual note such as
`[intro]` in an own-script job, or as the shot's exact `query` in a Director plan with pre-written scenes.
Write each fragment for the job's canvas. Python callers can inject a mapping or a callable that takes
the scene ID into `SvgKitMediaProvider`. Later PRs will add scene writing and the illustrated-explainer template.

Install the graphics renderer's Playwright Chromium headless shell. If Playwright is installed outside
`web/node_modules`, set `VS_PLAYWRIGHT_MODULE` to its `@playwright/test/index.mjs`. Still capture uses the
shared headless Chromium runner with a CSP that blocks external resources and data URLs, plus its
network and WebRTC controls. Capture has a 30-second wall-clock deadline, a 128 MiB V8 old-space limit,
and a 32 MiB PNG size cap.

The provider stores PNGs by `scene_digest` within the job's media work directory, with provenance
`{"source": "doodle-kit", "license": "generated"}`. A missing or unsafe fragment fails permanently.
Capture timeouts are retryable. Bundling an OFL font file remains a follow-up.
