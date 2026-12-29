"""
Bespoke handling for known properties the generic classifier can't model well.

Some properties are packed values (`kind: "bitfield"`) that mean nothing as a single
number. When we know the layout we describe it here and the platforms build friendlier
entities (one switch per bit) instead of the generic fallback. Anything not listed
degrades to a read-only diagnostic sensor — add an entry to give a param real controls.
"""

from __future__ import annotations

# Bitfield properties we know how to split into per-bit switches.
# Shape: {property: {"base": ..., "bits": {translation_key: mask}}}.
# Bit keys are translation keys used to name the generated per-bit entities.
# A write sends the reported mask with only the selected bit changed; with no
# reported mask the switch refuses rather than guess one.
# Different models can carry different enable/vendor bits in the same property.
BITFIELD_SWITCHES: dict[str, dict] = {
    "aiDetectType": {
        "base": 0x30000,
        "bits": {
            "detect_human": 0x2,
            "detect_vehicle": 0x4,
            "detect_pet": 0x8,
            "face_recognition": 0x1,
            # The app's "All motions" detection type: on, the camera also records
            # motion it doesn't classify; off is its "Humans only".
            "detect_other_motions": 0x8000,
        },
    },
}

# The T8N00 reports Human Detection and Human Recognition as independent
# groups. Keep the old bit numbers as the keys for existing switch IDs.
NVR_DETECTION_GROUPS = {
    0x1: 0x30000,
    0x2: 0x3,
    0x4: 0x4,
    0x8: 0x8,
    0x8000: 0x8000,
    0x40000: 0x40000,  # SDK type 7 is a complete group without a switch.
}
