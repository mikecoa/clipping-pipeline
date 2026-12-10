"""Visual style presets shared by the VidGen script and image pipeline."""

STYLES = {
    "realistic": {
        "label": "Realistic",
        "description": "Photorealistic live-action cinematography.",
        "image_model": "zimage",
        "prefix": "Photorealistic cinematic film still, shot on 35mm film in natural light.",
        "suffix": "Believable anatomy, natural skin texture, practical locations, subtle film grain, and true-to-life colors.",
        "negative": "cartoon, anime, plastic skin, waxy faces, CGI, oversaturated colors, subtitles, watermark",
        "default_kind": "motion",
        "motion_hint": "natural live-action movement and subtle handheld cinematography",
    },
    "semi-realistic": {
        "label": "Semi-realistic",
        "description": "Painterly game cinematics with grounded proportions.",
        "image_model": "flux2",
        "prefix": "Stylized semi-realistic digital painting in the style of a high-end game cinematic.",
        "suffix": "Believable human proportions, painterly surfaces, atmospheric depth, and dramatic directional lighting.",
        "negative": "photographic grain, chibi proportions, flat vector art, heavy outlines, subtitles, watermark",
        "default_kind": "motion",
        "motion_hint": "grounded game-cinematic animation with deliberate camera movement",
    },
    "pixar-3d": {
        "label": "Pixar / Disney 3D",
        "description": "Expressive characters in a polished 3D animated film.",
        "image_model": "flux2",
        "prefix": "Pixar / Disney 3D animated film still, soft global illumination and expressive big eyes.",
        "suffix": "Rounded character silhouettes, carefully modeled materials, soft shadows, and warm cinematic color grading.",
        "negative": "live action, flat vector art, anime linework, hard-edged blocks, uncanny faces, subtitles, watermark",
        "default_kind": "motion",
        "motion_hint": "smooth 3D animation with expressive poses and facial acting",
    },
    "anime": {
        "label": "Anime",
        "description": "Modern TV anime with clean linework and cel shading.",
        "image_model": "flux2",
        "prefix": "Modern TV anime key visual, hand-drawn 2D linework and crisp cel shading.",
        "suffix": "Expressive eyes, clean silhouettes, two-tone shadows, and richly painted backgrounds.",
        "negative": "photorealism, CGI, plastic materials, sketchy linework, subtitles, watermark",
        "default_kind": "motion",
        "motion_hint": "2D anime animation with clear key poses and restrained secondary motion",
    },
    "roblox": {
        "label": "Roblox",
        "description": "Bright Roblox scenes with blocky avatars and plastic materials.",
        "image_model": "flux2",
        "prefix": "3D render in the Roblox avatar style, blocky Roblox characters with simple cylindrical limbs.",
        "suffix": "Square torsos, simple face decals, smooth plastic shading, Roblox Studio lighting, and bright colors.",
        "negative": "realistic anatomy, complex textures, painterly strokes, game HUD, subtitles, watermark",
        "default_kind": "still",
        "motion_hint": "simple Roblox avatar animation with rigid blocky limbs",
    },
    "flat-cartoon": {
        "label": "Flat Cartoon",
        "description": "Bright 2D characters inspired by Indonesian YouTube story cartoons.",
        "image_model": "flux2",
        "prefix": "Flat 2D vector cartoon illustration in the style of Indonesian story cartoons, thick dark outlines.",
        "suffix": "Chibi characters with big heads, simple readable expressions, solid bright colors, and uncluttered backgrounds.",
        "negative": "3D render, photorealism, gradients, detailed textures, realistic proportions, subtitles, watermark",
        "default_kind": "still",
        "motion_hint": "simple 2D cutout animation with bold poses and clean outlines",
    },
    "stickman": {
        "label": "Stickman",
        "description": "Hand-drawn stick figures on minimal backgrounds.",
        "image_model": "flux2",
        "prefix": "Hand-drawn black stick figures with simple round heads on a plain white or very simple background.",
        "suffix": "Single-stroke limbs, sparse props, expressive body poses, and lots of blank space.",
        "negative": "realistic anatomy, rendered volume, complex backgrounds, shading, subtitles, watermark",
        "default_kind": "still",
        "motion_hint": "hand-drawn stick-figure animation with clear, exaggerated gestures",
    },
}


def image_prompt(style: str, scene_prompt: str, character_looks: list[str]) -> str:
    preset = STYLES[style]
    parts = [preset["prefix"], scene_prompt.strip()]
    looks = [look.strip() for look in character_looks if look.strip()]
    if looks:
        parts.append("Character appearances: " + "; ".join(looks))
        # with reference pictures the model likes to repeat a lone character in the
        # corners; say exactly who is there
        n = len(looks)
        parts.append(f"Exactly {n} {'person' if n == 1 else 'people'} in the picture, "
                     "each appearing only once; no other people, no extra copies.")
    parts.append(preset["suffix"])
    # the fast image models ignore negative prompts, so say it here: models trained on
    # screenshots otherwise draw player controls, captions or logos into the picture
    parts.append("A clean full-frame image: no text, no captions, no user interface, "
                 "no player controls, no logo, no watermark.")
    return "\n".join(filter(None, parts))


def video_prompt(style: str, scene_prompt: str) -> str:
    hint = STYLES[style]["motion_hint"]
    return "\n".join(filter(None, (scene_prompt.strip(), hint)))
