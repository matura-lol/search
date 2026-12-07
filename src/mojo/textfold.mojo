"""Fast path for ``normalize.search_text`` in Mojo (built by ``search_matugen.textfold``).

``search_text`` after the mojibake repair is a per-character mapping: every
codepoint folds (NFKD, combining marks dropped, ł/ø/đ mapped, lower-cased) to a
few ASCII letters/digits or to a separator; separators collapse to one space and
the ends are trimmed. ``textfold.py`` computes that mapping for the whole BMP
from the very Python functions ``search_text`` uses and substitutes it into
the TABLE placeholder below before compiling, so the output is identical by construction.

TABLE holds 4 bytes per codepoint: the output padded with '~', a ' ' for a
separator, or "!!!!" for a codepoint the table cannot express. ``fold`` returns
None for those, for codepoints past the BMP, and the caller uses Python instead.
"""

from std.os import abort
from std.python import PythonObject
from std.python.bindings import PythonModuleBuilder

comptime TABLE = "@TABLE@"
comptime SLOT = 4
comptime PAD: UInt8 = 126  # '~'
comptime SEP: UInt8 = 32  # ' '
comptime NONE: UInt8 = 33  # '!'


@export
def PyInit_textfold_native() -> PythonObject:
    try:
        var m = PythonModuleBuilder("textfold_native")
        m.def_function[fold]("fold")
        return m.finalize()
    except e:
        abort(String("error creating module: ", e))


def fold(text: PythonObject) raises -> PythonObject:
    var table = TABLE.as_bytes()
    var src = String(py=text)
    var data = src.as_bytes()
    var n = len(data)
    var out = List[UInt8](capacity=n)
    var pending = False
    var i = 0
    while i < n:
        # Decode one UTF-8 codepoint (valid UTF-8: it came from a Python str).
        var b0 = Int(data[i])
        var cp: Int
        if b0 < 0x80:
            cp = b0
            i += 1
        elif b0 < 0xE0:
            cp = ((b0 & 0x1F) << 6) | (Int(data[i + 1]) & 0x3F)
            i += 2
        elif b0 < 0xF0:
            cp = ((b0 & 0x0F) << 12) | ((Int(data[i + 1]) & 0x3F) << 6) | (Int(data[i + 2]) & 0x3F)
            i += 3
        else:
            return PythonObject(None)  # past the BMP: not in the table
        var base = cp * SLOT
        if table[base] == NONE:
            return PythonObject(None)
        for k in range(SLOT):
            var c = table[base + k]
            if c == PAD:
                break
            if c == SEP:
                pending = True
            else:
                if pending and len(out) > 0:
                    out.append(SEP)
                pending = False
                out.append(c)
    return PythonObject(String(unsafe_from_utf8=out))
