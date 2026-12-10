"""ComfyUI API graphs adapted from the official workflow templates."""

import logging


FLUX_MODEL = "flux-2-klein-4b-fp8.safetensors"
ZIMAGE_MODEL = "z_image_turbo_bf16.safetensors"
WAN_MODEL = "wan2.2_ti2v_5B_fp16.safetensors"
QWEN_ENCODER = "qwen_3_4b.safetensors"
WAN_ENCODER = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
MAX_REFS = 3
IMAGE_SIZES = {"vertical": (768, 1344), "landscape": (1344, 768), "square": (1024, 1024)}
VIDEO_SIZES = {"vertical": (704, 1280), "landscape": (1280, 704), "square": (960, 960)}


class _Graph(dict):
    def add(self, class_type, **inputs):
        node_id = str(len(self) + 1)
        self[node_id] = {"class_type": class_type, "inputs": inputs}
        return [node_id, 0]


def _flux(prompt, width, height, seed, refs):
    graph = _Graph()
    model = graph.add("UNETLoader", unet_name=FLUX_MODEL, weight_dtype="default")
    clip = graph.add("CLIPLoader", clip_name=QWEN_ENCODER, type="flux2", device="default")
    vae = graph.add("VAELoader", vae_name="flux2-vae.safetensors")
    positive = graph.add("CLIPTextEncode", clip=clip, text=prompt)
    negative = graph.add("ConditioningZeroOut", conditioning=positive)
    for name in refs[:MAX_REFS]:
        image = graph.add("LoadImage", image=name)
        scaled = graph.add("ImageScaleToTotalPixels", image=image, upscale_method="nearest-exact",
                           megapixels=1.0, resolution_steps=1)
        latent = graph.add("VAEEncode", pixels=scaled, vae=vae)
        positive = graph.add("ReferenceLatent", conditioning=positive, latent=latent)
    # At CFG 1 the sampler only evaluates positive conditioning, including references.
    guider = graph.add("CFGGuider", model=model, positive=positive, negative=negative, cfg=1.0)
    noise = graph.add("RandomNoise", noise_seed=seed)
    sampler = graph.add("KSamplerSelect", sampler_name="euler")
    sigmas = graph.add("Flux2Scheduler", steps=4, width=width, height=height)
    empty = graph.add("EmptyFlux2LatentImage", width=width, height=height, batch_size=1)
    samples = graph.add("SamplerCustomAdvanced", noise=noise, guider=guider, sampler=sampler,
                        sigmas=sigmas, latent_image=empty)
    pixels = graph.add("VAEDecode", samples=samples, vae=vae)
    graph.add("SaveImage", images=pixels, filename_prefix="vidgen/flux2")
    return dict(graph)


def _zimage(prompt, width, height, seed):
    graph = _Graph()
    model = graph.add("UNETLoader", unet_name=ZIMAGE_MODEL, weight_dtype="default")
    model = graph.add("ModelSamplingAuraFlow", model=model, shift=3.0)
    clip = graph.add("CLIPLoader", clip_name=QWEN_ENCODER, type="lumina2", device="default")
    vae = graph.add("VAELoader", vae_name="ae.safetensors")
    positive = graph.add("CLIPTextEncode", clip=clip, text=prompt)
    negative = graph.add("ConditioningZeroOut", conditioning=positive)
    empty = graph.add("EmptySD3LatentImage", width=width, height=height, batch_size=1)
    samples = graph.add("KSampler", model=model, seed=seed, steps=8, cfg=1.0,
                        sampler_name="res_multistep", scheduler="simple", denoise=1.0,
                        positive=positive, negative=negative, latent_image=empty)
    pixels = graph.add("VAEDecode", samples=samples, vae=vae)
    graph.add("SaveImage", images=pixels, filename_prefix="vidgen/zimage")
    return dict(graph)


def image(model, prompt, negative, width, height, seed, refs=()):
    """Build one PNG workflow. Both distilled templates use zero negative conditioning."""
    if width < 16 or height < 16 or width % 16 or height % 16:
        raise ValueError("Image dimensions must be positive multiples of 16.")
    if model == "flux2":
        return _flux(prompt, width, height, seed, refs)
    if model == "zimage":
        if refs:
            logging.getLogger(__name__).info("Z-Image Turbo ignores character references.")
        return _zimage(prompt, width, height, seed)
    raise ValueError(f"Unknown VidGen image model: {model}.")


def video(image_name, prompt, negative, width, height, frames=121, seed=0):
    """Build a 24 fps Wan image-to-video MP4 workflow."""
    if width < 32 or height < 32 or width % 32 or height % 32:
        raise ValueError("Wan dimensions must be positive multiples of 32.")
    if frames < 1 or frames % 4 != 1:
        raise ValueError("Wan frame count must have the form 4k + 1.")
    graph = _Graph()
    model = graph.add("UNETLoader", unet_name=WAN_MODEL, weight_dtype="default")
    model = graph.add("ModelSamplingSD3", model=model, shift=8.0)
    clip = graph.add("CLIPLoader", clip_name=WAN_ENCODER, type="wan", device="default")
    vae = graph.add("VAELoader", vae_name="wan2.2_vae.safetensors")
    positive = graph.add("CLIPTextEncode", clip=clip, text=prompt)
    negative = graph.add("CLIPTextEncode", clip=clip, text=negative)
    start = graph.add("LoadImage", image=image_name)
    latent = graph.add("Wan22ImageToVideoLatent", vae=vae, width=width, height=height,
                       length=frames, batch_size=1, start_image=start)
    samples = graph.add("KSampler", model=model, seed=seed, steps=20, cfg=5.0,
                        sampler_name="uni_pc", scheduler="simple", denoise=1.0,
                        positive=positive, negative=negative, latent_image=latent)
    images = graph.add("VAEDecode", samples=samples, vae=vae)
    movie = graph.add("CreateVideo", images=images, fps=24.0)
    graph.add("SaveVideo", video=movie, filename_prefix="vidgen/wan", format="mp4", codec="h264")
    return dict(graph)
