"""Generate synthetic ID images (fictional person) for the quick-extraction tests.

Run: python -m tests.make_id_samples   (writes tests/data/*.png)
"""

from pathlib import Path

import numpy as np
import pymupdf
import zxingcpp

from app.quick import check_digit

OUT = Path(__file__).parent / "data"

AAMVA = (
    "@\n\x1e\rANSI 636045090002DL00410235ZT02760008DLDAQWDL1234567\n"
    "DCSRIVERA GOMEZ\nDACELENA\nDADSOFIA\nDBB03141988\nDBC2\nDAYBRO\nDAZBLK\nDAU064 IN\nDAW140\n"
    "DAG2215 MAPLE AVE APT 4B\nDAIHOUSTON\nDAJTX\nDAK770190000\nDBA03142030\nDCGUSA\n\r"
)


def td3(surname: str, given: str, number: str, nat: str, dob: str, sex: str, expiry: str) -> list[str]:
    l1 = f"P<{nat}{surname.replace(' ', '<')}<<{given.replace(' ', '<')}".ljust(44, "<")[:44]
    num = number.ljust(9, "<")
    body = f"{num}{check_digit(num)}{nat}{dob}{check_digit(dob)}{sex}{expiry}{check_digit(expiry)}" + "<" * 14
    body += check_digit("<" * 14)
    composite = check_digit(body[0:10] + body[13:20] + body[21:43])
    return [l1, body + composite]


def td1_green_card(a_number: str, dob: str, sex: str, expiry: str, birth: str, surname: str, given: str) -> list[str]:
    l1 = f"C1USA{a_number}{check_digit(a_number)}SRC2190012345".ljust(30, "<")
    l2 = f"{dob}{check_digit(dob)}{sex}{expiry}{check_digit(expiry)}{birth}".ljust(29, "<")
    l2 += check_digit(l1[5:30] + l2[0:7] + l2[8:15] + l2[18:29])
    l3 = f"{surname.replace(' ', '<')}<<{given.replace(' ', '<')}".ljust(30, "<")[:30]
    return [l1, l2, l3]


def card(path: Path, title: str, mrz: list[str], size=(500, 330)) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=size[0], height=size[1])
    page.insert_text((30, 50), title, fontsize=14)
    page.insert_text((30, 90), "RIVERA GOMEZ, ELENA SOFIA", fontsize=11)
    y = size[1] - 18 * len(mrz) - 6
    for i, line in enumerate(mrz):
        page.insert_text((14, y + 18 * i), line, fontname="cour", fontsize=10.5 if len(line) == 44 else 14)
    page.get_pixmap(dpi=200).save(path)


def license_card(path: Path) -> None:
    img = np.asarray(zxingcpp.create_barcode(AAMVA, zxingcpp.BarcodeFormat.PDF417).to_image(scale=3))
    h, w = img.shape[:2]
    canvas = np.full((h + 120, w + 80), 255, dtype=np.uint8)
    canvas[60:60 + h, 40:40 + w] = img
    pymupdf.Pixmap(pymupdf.csGRAY, w + 80, h + 120, canvas.tobytes(), 0).save(path)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    card(OUT / "passport.png", "PASAPORTE  ESTADOS UNIDOS MEXICANOS",
         td3("RIVERA GOMEZ", "ELENA SOFIA", "G12345678", "MEX", "880314", "F", "310520"))
    card(OUT / "green_card_back.png", "",
         td1_green_card("098765432", "880314", "F", "300611", "MEX", "RIVERA GOMEZ", "ELENA SOFIA"), size=(380, 240))
    license_card(OUT / "drivers_license_back.png")
    print("wrote", sorted(p.name for p in OUT.iterdir()))
