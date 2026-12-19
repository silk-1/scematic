#!/usr/bin/env python3
"""Собирает палитру блоков (усреднённые цвета текстур) в scematic/data/blocks.json.

Скрипт нужен только разработчику: он требует распакованный пакет
`minecraft-assets` (npm), из которого берутся PNG-текстуры блоков Minecraft
1.20.2. В обычной работе программы он не нужен — готовый blocks.json уже
лежит в репозитории.

Пример:
    npm pack minecraft-assets@1.19.0 && tar xzf minecraft-assets-*.tgz
    python tools/build_palette.py package/minecraft-assets/data/1.20.2

Результат: scematic/data/blocks.json
    {"version": "1.20.2", "blocks": [{"id": "minecraft:stone",
                                       "name": "Камень",
                                       "color": "#7d7d7d",
                                       "family": "stone"}, ...]}
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from PIL import Image

# --- какие блоки попадают в палитру ---------------------------------------
INCLUDE_EXACT = {
    "stone", "smooth_stone", "cobblestone", "mossy_cobblestone", "granite",
    "polished_granite", "diorite", "polished_diorite", "andesite",
    "polished_andesite", "deepslate", "cobbled_deepslate", "polished_deepslate",
    "deepslate_bricks", "deepslate_tiles", "chiseled_deepslate", "tuff",
    "calcite", "dripstone_block", "basalt", "polished_basalt", "smooth_basalt",
    "blackstone", "polished_blackstone", "gilded_blackstone",
    "blackstone_bricks", "polished_blackstone_bricks", "obsidian",
    "crying_obsidian", "magma_block", "glowstone", "sea_lantern", "shroomlight",
    "netherrack", "nether_bricks", "red_nether_bricks", "soul_sand", "soul_soil",
    "end_stone", "end_stone_bricks", "purpur_block", "purpur_pillar",
    "bone_block", "bricks", "mud_bricks", "packed_mud", "mud", "clay",
    "gravel", "dirt", "coarse_dirt", "rooted_dirt", "podzol", "mycelium",
    "grass_block", "moss_block", "snow_block", "ice", "packed_ice", "blue_ice",
    "sand", "red_sand", "sandstone", "chiseled_sandstone", "cut_sandstone",
    "smooth_sandstone", "red_sandstone", "chiseled_red_sandstone",
    "cut_red_sandstone", "smooth_red_sandstone",
    "quartz_block", "chiseled_quartz_block", "quartz_pillar", "smooth_quartz",
    "prismarine", "prismarine_bricks", "dark_prismarine", "stone_bricks",
    "mossy_stone_bricks", "cracked_stone_bricks", "chiseled_stone_bricks",
    "iron_block", "gold_block", "diamond_block", "emerald_block",
    "lapis_block", "redstone_block", "coal_block", "copper_block",
    "exposed_copper", "weathered_copper", "oxidized_copper",
    "raw_iron_block", "raw_copper_block", "raw_gold_block", "amethyst_block",
    "netherite_block", "ancient_debris", "honeycomb_block", "hay_block",
    "sponge", "target", "note_block", "jukebox", "bookshelf", "crafting_table",
    "furnace", "smooth_basalt", "terracotta", "tinted_glass", "glass",
    "bamboo_block", "melon", "pumpkin", "mushroom_stem", "red_mushroom_block",
    "brown_mushroom_block", "ochre_froglight", "verdant_froglight",
    "pearlescent_froglight", "sculk", "sculk_catalyst", "basalt",
}
INCLUDE_PATTERNS = [
    r"^(\w+)_wool$",
    r"^(\w+)_concrete$",
    r"^(\w+)_terracotta$",
    r"^(\w+)_glazed_terracotta$",
    r"^(\w+)_planks$",
    r"^(\w+)_log$",
    r"^(\w+)_wood$",
    r"^stripped_(\w+)_log$",
    r"^stripped_(\w+)_wood$",
    r"^(\w+)_leaves$",
    r"^(\w+)_stained_glass$",
    r"^(\w+)_glass$",
]
BLACKLIST = {
    "waxed_copper_block", "oak_leaves_flowering", "dead_bush",
}
# русские подписи для частых семейств
FAMILY_RU = {
    "wool": "шерсть", "concrete": "бетон", "terracotta": "терракота",
    "glazed_terracotta": "глазурованная терракота", "planks": "доски",
    "log": "бревно", "wood": "древесина", "leaves": "листва",
    "stained_glass": "стекло", "glass": "стекло", "stone": "камень",
    "metal": "металл",
}


# Текстуры листвы и травы в Minecraft серые — цвет им даёт биомный тинт.
# Здесь — цвета «равнины» (plains), чтобы палитра выглядела как в игре.
TINTS = {
    "oak_leaves": "#77ab2f",
    "jungle_leaves": "#77ab2f",
    "acacia_leaves": "#77ab2f",
    "dark_oak_leaves": "#77ab2f",
    "mangrove_leaves": "#77ab2f",
    "birch_leaves": "#80a755",
    "spruce_leaves": "#619961",
    "grass_block": "#91bd59",
}
# Для этих блоков берём другую грань текстуры
TEXTURE_KEY_OVERRIDE = {
    "grass_block": "top",
}


def family_of(name: str) -> str:
    for suffix, fam in (
        ("_wool", "wool"), ("_concrete", "concrete"),
        ("_glazed_terracotta", "glazed_terracotta"),
        ("_terracotta", "terracotta"), ("_stained_glass", "stained_glass"),
        ("_glass", "glass"), ("_planks", "planks"), ("_leaves", "leaves"),
        ("_log", "log"), ("_wood", "wood"), ("_block", "metal"),
    ):
        if name.endswith(suffix):
            return fam
    return "stone"


def resolve_textures(models: dict, model_id: str) -> dict:
    """Собирает textures из модели с учётом parent-цепочек."""
    model_id = model_id.replace("minecraft:block/", "").replace("minecraft:", "")
    texts: dict = {}
    seen = set()
    cur = model_id
    while cur and cur not in seen:
        seen.add(cur)
        node = models.get("minecraft:block/" + cur) or models.get(cur)
        if not node:
            break
        for key, val in (node.get("textures") or {}).items():
            texts.setdefault(key, val)
        parent = node.get("parent")
        cur = parent.replace("minecraft:block/", "") if parent else None
    return texts


def avg_color(path: Path) -> tuple[int, int, int, int]:
    """Средний цвет непрозрачных пикселей (первый кадр анимации)."""
    img = Image.open(path).convert("RGBA")
    if img.height > img.width and img.height % img.width == 0:
        img = img.crop((0, 0, img.width, img.width))  # анимация: первый кадр
    px = img.load()
    w, h = img.size
    r = g = b = n = 0
    for y in range(h):
        for x in range(w):
            cr, cg, cb, ca = px[x, y]
            if ca < 128:
                continue
            r += cr
            g += cg
            b += cb
            n += 1
    if not n:
        return (0, 0, 0, 0)
    return (r // n, g // n, b // n, 255)


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    data_dir = Path(sys.argv[1])
    models = json.loads((data_dir / "blocks_models.json").read_text())
    entries = json.loads((data_dir / "blocks_textures.json").read_text())
    models = {k: v for k, v in models.items()} if isinstance(models, dict) else {}

    out = []
    for entry in entries:
        name = entry["name"]
        if name in BLACKLIST:
            continue
        if name not in INCLUDE_EXACT and not any(
            re.match(p, name) for p in INCLUDE_PATTERNS
        ):
            continue
        textures = resolve_textures(models, entry.get("model") or "")
        pick = None
        override = TEXTURE_KEY_OVERRIDE.get(name)
        if override and textures.get(override):
            pick = textures[override]
        for key in ("all", "side", "texture", "top", "wall", "end", "bottom"):
            if pick:
                break
            val = textures.get(key)
            if val:
                pick = val
                break
        if pick is None and entry.get("texture"):
            pick = entry["texture"]
        if not pick:
            continue
        pick = pick.replace("minecraft:block/", "").replace("minecraft:blocks/", "")
        pick = pick.replace("blocks/", "")
        png = data_dir / "blocks" / (pick + ".png")
        if not png.exists():
            continue
        r, g, b, a = avg_color(png)
        if a == 0:
            continue
        tint = TINTS.get(name)
        if tint:
            # серая текстура * биомный тинт: яркость текстуры задаёт оттенок,
            # но не затемняет цвет полностью (в игре так и выглядит)
            tr, tg, tb = int(tint[1:3], 16), int(tint[3:5], 16), int(tint[5:7], 16)
            mean = (r + g + b) / 3.0
            k = min(1.0, 0.62 + 0.38 * mean / 255.0)
            r, g, b = int(tr * k), int(tg * k), int(tb * k)
        out.append(
            {
                "id": "minecraft:" + name,
                "color": "#%02x%02x%02x" % (r, g, b),
                "family": family_of(name),
            }
        )

    out.sort(key=lambda x: x["id"])
    result = {"version": "1.20.2", "blocks": out}
    dest = Path(__file__).resolve().parent.parent / "scematic" / "data" / "blocks.json"
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=0) + "\n")
    print(f"blocks: {len(out)} -> {dest}")


if __name__ == "__main__":
    main()
