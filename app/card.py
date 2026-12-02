"""The result card: a square picture of a finished match to send in a chat. Drawn with Pillow and the Inter font.
Names are drawn as typed; emoji and rare characters the font lacks show as boxes, so they are left out."""
import io
import os

from PIL import Image, ImageDraw, ImageFont

SIZE = 1080
GREEN, LIME, INK, WHITE, MUTED = (20, 67, 47), (214, 242, 60), (23, 34, 28), (255, 255, 255), (190, 210, 196)
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "logo-mail.png")


FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")


def font(size, bold=False):
    """Inter (app/fonts, with å ä ö and friends); Pillow's own font if the file is missing."""
    try:
        return ImageFont.truetype(os.path.join(FONTS, "Inter-Bold.otf" if bold else "Inter-Regular.otf"), size)
    except OSError:
        return ImageFont.load_default(size=size)


def clean(text):
    """Drops characters outside the font's range (emoji and the like) instead of drawing boxes."""
    return "".join(c for c in text if ord(c) < 0x2000 or 0x2010 <= ord(c) <= 0x206F).strip() or "?"


def fit(draw, text, size, width, bold=False):
    """The biggest font (down from `size`) in which `text` is at most `width` wide, and the text, cut with … if needed."""
    while size > 22 and draw.textlength(text, font=font(size, bold)) > width:
        size -= 2
    f = font(size, bold)
    while len(text) > 1 and draw.textlength(text, font=f) > width:
        text = text[:-2] + "…"
    return f, text


def result_card(m, badge_text=(), host=""):
    """PNG bytes. m is a finished match as the app loads it (names, sets, winner, played, place)."""
    img = Image.new("RGB", (SIZE, SIZE), GREEN)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, SIZE, 18], fill=LIME)
    try:
        logo = Image.open(LOGO).convert("RGBA").resize((110, 110))
        img.paste(logo, (60, 56), logo)
    except OSError:
        pass
    d.text((190, 84), "TENNIS TRACKER", font=font(40, True), fill=WHITE)
    d.text((190, 132), "RESULT", font=font(30), fill=LIME)
    meta = " · ".join(x for x in (m["played"], m["place"]) if x)
    f, t = fit(d, meta, 34, SIZE - 120)
    d.text((60, 210), t, font=f, fill=MUTED)

    # one row per player: name, the sets, a trophy mark for the winner
    sets = m["sets"]
    col = min(130, (SIZE - 120 - 430) // max(1, len(sets)))
    top = 290
    for side in (0, 1):
        y = top + side * 190
        won = m["winner"] == side
        d.rounded_rectangle([60, y, SIZE - 60, y + 160], radius=26, fill=WHITE if won else (31, 86, 62))
        ink = INK if won else WHITE
        f, t = fit(d, clean(m["names"][side]), 64, 400, True)
        d.text((92, y + 80), t, font=f, fill=ink, anchor="lm")
        x = SIZE - 92
        for s in reversed(sets):
            score = str(s["score"][side])
            d.text((x, y + 80), score, font=font(84 if won else 76, won), fill=ink, anchor="rm")
            if s.get("tb") and s["score"][side] < s["score"][1 - side]:
                d.text((x + 4, y + 40), str(s["tb"][side]), font=font(30), fill=ink, anchor="lm")
            x -= col
    d.text((SIZE // 2, 706), f"{clean(m['names'][m['winner']])} wins", font=font(58, True), fill=LIME, anchor="mm")
    y = 786
    for line in list(badge_text)[:4]:
        f, t = fit(d, clean(line), 38, SIZE - 160)
        d.text((SIZE // 2, y), t, font=f, fill=WHITE, anchor="mm")
        y += 56
    if host:
        d.text((SIZE // 2, SIZE - 52), host, font=font(30), fill=MUTED, anchor="mm")
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()
