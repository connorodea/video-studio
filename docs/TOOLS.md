# Media Tools

| Tool | Category | Summary | License / Provider |
|---|---|---|---|
| `bg-extend` | image | Extend an image canvas to a new aspect ratio or size by outpainting its edges via a commercially licensed hosted model (`fal-ai/flux-pro/v1/fill` or `black-forest-labs/flux-fill-pro`), with pre-run cost estimation. | Commercial API (Black Forest Labs FLUX.1 [pro] Fill) |
| `object-remove` | image | Inpaint a masked or boxed region out of a rights-attested image using local LaMa (Apache-2.0) or hosted inpainting (`allenhooo/lama` on Replicate, `fal-ai/flux-pro/v1/fill` on fal.ai). Requires input asset rights attestation and refuses third-party mark removal. | Apache-2.0 (`advimman/lama`) / Commercial API |
| `object-remove-video` | video | Remove a masked or boxed object across a rights-attested video with temporal consistency via hosted Wan 2.1 VACE (`fal-ai/wan-vace-14b/inpainting` or `wan-video/wan-2.1-vace`), with pre-run cost estimation. Requires rights attestation and refuses third-party mark removal. | Apache-2.0 (Alibaba Wan 2.1 VACE) |
| `talking-photo` | video | Animate a consented portrait photo into a lip-synced video from speech audio or synthesized Video Studio TTS via hosted commercial models (`wan-video/wan-2.2-s2v` or `fal-ai/veed/fabric-1.0`, zero InsightFace dependency), storing consent attestation and embedding AI disclosure metadata in the output MP4. | Apache-2.0 (Wan 2.2 S2V) / Commercial API (VEED Fabric 1.0) |
