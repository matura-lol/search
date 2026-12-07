"""High-performance Mojo accelerator for text normalization and mojibake detection."""

from std.os import abort
from std.python import Python, PythonObject
from std.python.bindings import PythonModuleBuilder
from std.collections import List

@export
def PyInit_fast_normalize() abi("C") -> PythonObject:
    try:
        var mb = PythonModuleBuilder("fast_normalize")
        mb.def_function[py_looks_legacy]("looks_legacy")
        mb.def_function[py_sanitize_text]("sanitize_text")
        return mb.finalize()
    except e:
        abort(String("error creating Mojo fast_normalize module: ", e))

def get_lookup_table() -> List[UInt8]:
    var table = List[UInt8](length=512, fill=0)

    # Strong hints (kind = 1)
    var strong: List[Int] = [
        132, 140, 143, 148, 156, 159, 165, 175, 191, 198,
        202, 209, 230, 234, 241, 338, 339
    ]
    for i in range(len(strong)):
        table[strong[i]] = 1

    # Weak hints (kind = 2)
    var weak: List[Int] = [179, 185]
    for i in range(len(weak)):
        table[weak[i]] = 2

    # Polish letters (kind = 3)
    var polish: List[Int] = [
        211, 243, 260, 261, 262, 263, 280, 281, 321, 322,
        323, 324, 346, 347, 377, 378, 379, 380
    ]
    for i in range(len(polish)):
        table[polish[i]] = 3

    return table^

def looks_legacy_internal(text: String) -> Bool:
    var table = get_lookup_table()
    var data = text.as_bytes()
    var n = len(data)
    var weak = 0
    var real = 0
    var i = 0

    while i < n:
        var b0 = Int(data[i])
        var cp: Int
        if b0 < 0x80:
            cp = b0
            i += 1
        elif b0 < 0xE0:
            if i + 1 < n:
                cp = ((b0 & 0x1F) << 6) | (Int(data[i + 1]) & 0x3F)
                i += 2
            else:
                break
        elif b0 < 0xF0:
            i += 3
            continue
        else:
            i += 4
            continue

        if cp < 512:
            var kind = table[cp]
            if kind == 1:
                return True
            elif kind == 2:
                weak += 1
            elif kind == 3:
                real += 1
                if real > 1 and weak < 2:
                    return False

    return weak >= 2 and real <= 1

def py_looks_legacy(text_obj: PythonObject) raises -> PythonObject:
    var text = String(py=text_obj)
    return looks_legacy_internal(text)

def py_sanitize_text(val_obj: PythonObject, limit_obj: PythonObject) raises -> PythonObject:
    if val_obj is None:
        return String("")
    var s = String(py=val_obj)
    var limit = Int(py=limit_obj)
    var data = s.as_bytes()
    var n = len(data)
    var out = List[UInt8](capacity=n)

    for i in range(n):
        var b = data[i]
        # Check control chars: \x00-\x08, \x0b-\x0c, \x0e-\x1f, \x7f, \r, \n, \t
        if (b < 32) or (b == 127):
            out.append(32)
        else:
            out.append(b)

    var res = String(unsafe_from_utf8=out^)
    var stripped = res.strip()
    var cp_len = len(stripped.codepoints())
    if cp_len > limit:
        return String(stripped[codepoint=0:limit]).strip()
    return stripped
