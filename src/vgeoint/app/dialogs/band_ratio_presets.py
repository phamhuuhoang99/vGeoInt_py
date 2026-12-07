"""Ready-made band ratio / normalized difference formulas for "Tính toán trên ảnh".

Each preset is a template over band roles (Blue, Green, Red, NIR, SWIR1, SWIR2, or two free bands A/B);
`guess_roles` finds the roles from the band descriptions of common sensors and `build_expression` turns a
preset into a raster calculator expression on "layer@kN" references. The user can still edit the result.
"""

import re
from dataclasses import dataclass

ROLE_LABELS = {
    "blue": "Blue (lam)",
    "green": "Green (lục)",
    "red": "Red (đỏ)",
    "nir": "NIR (cận hồng ngoại)",
    "swir1": "SWIR1 (~1,6 µm)",
    "swir2": "SWIR2 (~2,2 µm)",
    "a": "Kênh A",
    "b": "Kênh B",
}


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    template: str  # roles in braces, e.g. "({nir} - {red}) / ({nir} + {red})"
    note: str = ""

    @property
    def roles(self) -> list[str]:
        return list(dict.fromkeys(re.findall(r"\{(\w+)\}", self.template)))

    def formula(self) -> str:
        """The template with role names, to show the user."""
        return self.template.format(**{r: r.upper() for r in self.roles})


PRESETS = [
    Preset("ndvi", "NDVI – chỉ số thực vật chuẩn hóa", "({nir} - {red}) / ({nir} + {red})",
           "Từ -1 đến 1; thực vật dày > 0,5, nước < 0."),
    Preset("rvi", "RVI – tỷ số thực vật (NIR / Red)", "{nir} / {red}",
           "Tỷ số đơn; thực vật cho giá trị lớn (> 2), đất trống và nước ~1 hoặc nhỏ hơn."),
    Preset("gndvi", "GNDVI – chỉ số thực vật kênh lục", "({nir} - {green}) / ({nir} + {green})",
           "Nhạy với hàm lượng diệp lục hơn NDVI."),
    Preset("savi", "SAVI – chỉ số thực vật hiệu chỉnh đất (L = 0,5)",
           "1.5 * ({nir} - {red}) / ({nir} + {red} + 0.5)",
           "Dùng cho ảnh phản xạ 0–1; ảnh đã nhân hệ số (vd. Sentinel-2 ×10000) cần chia trước."),
    Preset("ndwi", "NDWI – chỉ số nước (McFeeters)", "({green} - {nir}) / ({green} + {nir})",
           "Mặt nước > 0, thực vật và đất < 0."),
    Preset("mndwi", "MNDWI – chỉ số nước cải tiến", "({green} - {swir1}) / ({green} + {swir1})",
           "Tách nước khỏi khu dân cư tốt hơn NDWI; cần kênh SWIR."),
    Preset("ndbi", "NDBI – chỉ số đô thị / xây dựng", "({swir1} - {nir}) / ({swir1} + {nir})",
           "Bề mặt xây dựng, đất trống > 0; thực vật < 0."),
    Preset("ndmi", "NDMI – chỉ số độ ẩm", "({nir} - {swir1}) / ({nir} + {swir1})",
           "Độ ẩm của thực vật; giá trị cao là ẩm."),
    Preset("nbr", "NBR – chỉ số vùng cháy", "({nir} - {swir2}) / ({nir} + {swir2})",
           "Vùng cháy cho giá trị thấp; so sánh hai thời điểm (dNBR) để đánh giá mức cháy."),
    Preset("iron", "Tỷ số oxit sắt (Red / Blue)", "{red} / {blue}", "Đất, đá giàu oxit sắt cho giá trị cao."),
    Preset("clay", "Tỷ số khoáng sét (SWIR1 / SWIR2)", "{swir1} / {swir2}",
           "Khoáng vật sét, đá biến đổi nhiệt dịch cho giá trị cao."),
    Preset("ratio", "Tỷ số hai kênh tùy chọn (A / B)", "{a} / {b}"),
    Preset("nd", "Hiệu chuẩn hóa hai kênh tùy chọn ((A - B) / (A + B))", "({a} - {b}) / ({a} + {b})"),
]
PRESET_BY_KEY = {p.key: p for p in PRESETS}

# Band number -> role, by sensor
_SENTINEL2 = {"2": "blue", "3": "green", "4": "red", "8": "nir", "11": "swir1", "12": "swir2"}
_LANDSAT89 = {"2": "blue", "3": "green", "4": "red", "5": "nir", "6": "swir1", "7": "swir2"}
_FOUR_BAND = {"1": "blue", "2": "green", "3": "red", "4": "nir"}  # VNREDSat-1, SPOT 6/7, PlanetScope 4b...
_WORDS = {
    "blue": ("blue", "lam"),
    "green": ("green", "lục", "luc"),
    "red": ("red", "đỏ"),
    "nir": ("nir", "near infrared", "near-infrared", "cận hồng ngoại"),
    "swir1": ("swir1", "swir 1", "swir16"),
    "swir2": ("swir2", "swir 2", "swir22"),
}
_CODE = re.compile(r"^(?:sr_|toa_)?b(?:and)?[ _]?0*(\d{1,2})(a?)$")


def _code(description: str):
    """("4", "") for "B04", "B4", "SR_B4", "band 4"; ("8", "a") for "B8A"; None otherwise."""
    m = _CODE.match(description.strip().lower())
    return (m.group(1), m.group(2)) if m else None


def guess_roles(descriptions: list[str]) -> dict[str, int]:
    """role -> 1-based band number, from the band descriptions (missing roles are left out)."""
    descs = [(d or "").strip().lower() for d in descriptions]
    roles: dict[str, int] = {}
    for i, d in enumerate(descs, start=1):  # explicit names ("Red", "NIR"...)
        if "edge" in d:  # "Red edge" is not the red band
            continue
        for role, words in _WORDS.items():
            if role not in roles and any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", d) for w in words):
                roles[role] = i
    codes = [_code(d) for d in descs]
    if any(codes):
        raw = [d for d in descs if d]
        if any(c and c[1] for c in codes) or any(re.match(r"^b0\d$", d) for d in raw) or \
                any(c and c[0] in ("11", "12") for c in codes):
            table = _SENTINEL2
        elif any(d.startswith("sr_b") for d in raw) or len(descs) >= 6:
            table = _LANDSAT89
        else:
            table = _FOUR_BAND
        for i, c in enumerate(codes, start=1):
            if not c:
                continue
            role = table.get(c[0]) if not c[1] else ("nir" if table is _SENTINEL2 else None)  # B8A: narrow NIR
            if role:
                roles.setdefault(role, i)  # B8 comes before B8A in Sentinel-2 stacks
    elif len(descs) == 4 and not roles:
        roles = {role: int(n) for n, role in _FOUR_BAND.items()}
    return roles


def quote(ref: str) -> str:
    return '"' + ref.replace('"', '\\"') + '"'


def build_expression(preset: Preset, refs: dict[str, str]) -> str:
    """The preset with each role replaced by its quoted band reference ("layer@kN")."""
    missing = [r for r in preset.roles if r not in refs]
    if missing:
        raise KeyError(", ".join(ROLE_LABELS[r] for r in missing))
    return preset.template.format(**{r: quote(refs[r]) for r in preset.roles})
