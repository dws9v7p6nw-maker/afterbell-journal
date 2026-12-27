"""Which look the journal uses, and that look's design tokens, stylesheet and icon.

Two looks ship with the journal. View → Look switches between them; the change shows after a restart:
  classic  the usual one: TradingView's dark colours, raised panels, no blue (style_classic.py)
  phone    matching the phone app's Current look: true black, Source Serif, hairline sections,
           P/L as soft green / red tags, white for whatever is chosen (style_phone.py)

Design previews: three candidate directions from the design lab, listed under the two in View → Look and
switched the same way (style_lab.py builds them from their token sheets):
  lab_a    Terminal   graphite, DIN type, one amber signal, square edges, dense ruled data   (style_lab_a.py)
  lab_b    Maison     warm ink black, ivory serif headlines, brass hairlines, nothing boxed  (style_lab_b.py)
  lab_c    Ledger     warm paper, black ink, Swiss type, fine rules: the daylight look       (style_lab_c.py)

Every screen imports its colours, fonts and spacing from here, so they all follow the chosen look.
The choice is saved in look.json in the data folder.
"""
import json

from config import DATA_DIR

LOOKS = {"classic": "Classic look (TradingView dark)", "phone": "Serif look (like the phone app)"}
LAB_LOOKS = {"lab_a": "A · Terminal", "lab_b": "B · Maison", "lab_c": "C · Ledger"}
ALL_LOOKS = {**LOOKS, **LAB_LOOKS}   # what View → Look offers
DEFAULT_LOOK = "classic"
_LOOK_FILE = DATA_DIR / "look.json"


def saved_look() -> str:
    try:
        look = json.loads(_LOOK_FILE.read_text(encoding="utf-8")).get("look")
    except Exception:  # no choice saved yet, or the file is unreadable
        look = None
    return look if look in ALL_LOOKS else DEFAULT_LOOK


def save_look(look: str):
    _LOOK_FILE.write_text(json.dumps({"look": look}), encoding="utf-8")


LOOK = saved_look()   # decided once, when the journal starts
PHONE = LOOK == "phone"
LAB = LOOK in LAB_LOOKS

if PHONE:
    from style_phone import *  # noqa: F401,F403
elif LOOK == "lab_a":
    from style_lab_a import *  # noqa: F401,F403
elif LOOK == "lab_b":
    from style_lab_b import *  # noqa: F401,F403
elif LOOK == "lab_c":
    from style_lab_c import *  # noqa: F401,F403
else:
    from style_classic import *  # noqa: F401,F403

# The answers to a question in the Stats charts and tables, in every look: the look's main text colour and its amber in
# turn (the one restrained colour besides profit / loss), Not answered in muted grey. Green and red stay for P/L.
ANSWER_COLOURS = (TEXT, WARN)  # noqa: F405 (from the look)


def caps(text: str) -> str:
    """Section and field labels: capitals in the classic look, normal case in the new one.
    Lab looks with UPPER_LABELS keep units and mixed-case names as they are ("15m CHoCH", not "15M CHOCH")."""
    if LAB:
        return lab_caps(text) if UPPER_LABELS else text  # noqa: F405 (from the lab look)
    return text if PHONE else text.upper()
