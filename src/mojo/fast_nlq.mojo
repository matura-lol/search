"""High-performance Mojo accelerator for NLQ stemming, domain anchoring, and subject routing."""

from std.python import Python, PythonObject
from std.python.bindings import PythonModuleBuilder
from std.collections import List, Dict, Set
from std.os import abort

@export
def PyInit_fast_nlq() abi("C") -> PythonObject:
    try:
        var mb = PythonModuleBuilder("fast_nlq")
        _ = mb.add_type[MojoNLQ]("MojoNLQ")
            .def_py_init[MojoNLQ.py_init]()
            .def_method[MojoNLQ.py_token_stem]("token_stem")
            .def_method[MojoNLQ.py_subject_hint]("subject_hint")
            .def_method[MojoNLQ.py_is_domain_anchor]("is_domain_anchor")
            .def_method[MojoNLQ.py_analyze_query]("analyze_query")
        return mb.finalize()
    except e:
        abort(String("error creating Mojo fast_nlq module: ", e))

@fieldwise_init
struct StemResult(Movable):
    var stem: String
    var matched_kw: Bool

@fieldwise_init
struct MojoNLQ(Movable, Writable):
    var subjects: List[String]
    var all_keywords: List[String]
    var keyword_subject_idx: List[Int]
    var all_keywords_set: Set[String]
    var stem_suffixes: List[String]
    var short_kw_endings: Set[String]
    var generic_class_words_list: List[String]

    def write_to[W: Writer](self, mut writer: W):
        writer.write(String("MojoNLQ(subjects=") + String(len(self.subjects)) + String(", keywords=") + String(len(self.all_keywords)) + String(")"))

    @staticmethod
    def py_init(out self: MojoNLQ, args: PythonObject, kwargs: PythonObject) raises:
        var subjects_obj = args[0]
        var kw_lists_obj = args[1]
        var suffixes_obj = args[2]
        var endings_obj = args[3]
        var generic_obj = args[4]

        var subjects = List[String]()
        var all_keywords = List[String]()
        var keyword_subject_idx = List[Int]()
        var all_keywords_set = Set[String]()
        var stem_suffixes = List[String]()
        var short_kw_endings = Set[String]()
        var generic_class_words_list = List[String]()

        for i in range(len(subjects_obj)):
            var subj = String(py=subjects_obj[i])
            subjects.append(subj)
            var kws = kw_lists_obj[i]
            for j in range(len(kws)):
                var kw = String(py=kws[j])
                all_keywords.append(kw)
                keyword_subject_idx.append(i)
                all_keywords_set.add(kw)

        for i in range(len(suffixes_obj)):
            stem_suffixes.append(String(py=suffixes_obj[i]))

        for i in range(len(endings_obj)):
            short_kw_endings.add(String(py=endings_obj[i]))

        for i in range(len(generic_obj)):
            generic_class_words_list.append(String(py=generic_obj[i]))

        self = Self(
            subjects^,
            all_keywords^,
            keyword_subject_idx^,
            all_keywords_set^,
            stem_suffixes^,
            short_kw_endings^,
            generic_class_words_list^,
        )

    def kw_fits(self, token: String, token_len: Int, kw: String, kw_len: Int) -> Bool:
        if kw_len > 4:
            return True
        var ending = String(token[byte=kw_len:token_len])
        return ending in self.short_kw_endings

    def token_stem_internal(self, token: String) -> StemResult:
        var token_len = token.byte_length()
        if token_len == 0:
            return StemResult("", False)
        var best_exact_kw = String("")
        var best_fallback_kw = String("")
        for i in range(len(self.all_keywords)):
            var kw = self.all_keywords[i]
            var kw_len = kw.byte_length()
            if token.startswith(kw) and self.kw_fits(token, token_len, kw, kw_len):
                if kw_len > best_exact_kw.byte_length():
                    best_exact_kw = kw
            elif (
                token_len >= 4
                and token_len >= kw_len - 2
                and kw.startswith(token)
                and kw_len > best_fallback_kw.byte_length()
            ):
                best_fallback_kw = kw

        var matched_kw = (best_exact_kw.byte_length() > 0) or (best_fallback_kw.byte_length() > 0)
        if best_exact_kw.byte_length() > 0:
            return StemResult(best_exact_kw, matched_kw)
        if best_fallback_kw.byte_length() > 0:
            return StemResult(token, matched_kw)

        for i in range(len(self.stem_suffixes)):
            var suffix = self.stem_suffixes[i]
            var s_len = suffix.byte_length()
            if token_len - s_len >= 3 and token.endswith(suffix):
                return StemResult(String(token[byte=0:token_len - s_len]), matched_kw)
        return StemResult(token, matched_kw)

    def is_anchor_internal(self, token: String, stem: String, matched_kw: Bool) -> Bool:
        var token_len = token.byte_length()
        if token_len <= 1:
            return False

        for i in range(len(self.generic_class_words_list)):
            var g = self.generic_class_words_list[i]
            if stem == g or g.startswith(stem):
                return False
            if stem.startswith(g):
                var is_specific = False
                for j in range(len(self.all_keywords)):
                    var kw = self.all_keywords[j]
                    if stem == kw and kw.byte_length() > g.byte_length():
                        is_specific = True
                        break
                if not is_specific:
                    return False

        return matched_kw

    @staticmethod
    def py_token_stem(py_self: PythonObject, token_obj: PythonObject) raises -> PythonObject:
        var self_ptr = py_self.downcast_value_ptr[Self]()
        var token = String(py=token_obj)
        var res = self_ptr[].token_stem_internal(token)
        return res.stem

    @staticmethod
    def py_is_domain_anchor(py_self: PythonObject, token_obj: PythonObject) raises -> PythonObject:
        var self_ptr = py_self.downcast_value_ptr[Self]()
        var token = String(py=token_obj)
        var stem_res = self_ptr[].token_stem_internal(token)
        return self_ptr[].is_anchor_internal(token, stem_res.stem, stem_res.matched_kw)

    @staticmethod
    def py_subject_hint(py_self: PythonObject, tokens_obj: PythonObject) raises -> PythonObject:
        var self_ptr = py_self.downcast_value_ptr[Self]()
        var n_tokens = len(tokens_obj)
        if n_tokens == 0:
            return None

        var scores = Dict[String, Int]()
        for t_idx in range(n_tokens):
            var token = String(py=tokens_obj[t_idx])
            var token_len = token.byte_length()
            var best_subj = String("")
            var best_len = 0
            for i in range(len(self_ptr[].all_keywords)):
                var kw = self_ptr[].all_keywords[i]
                var kw_len = kw.byte_length()
                var matches = token.startswith(kw) or (
                    token_len >= 4 and token_len >= kw_len - 2 and kw.startswith(token)
                )
                if matches and kw_len > best_len:
                    best_len = kw_len
                    best_subj = self_ptr[].subjects[self_ptr[].keyword_subject_idx[i]]
            if best_subj.byte_length() > 0:
                scores[best_subj] = scores.get(best_subj, 0) + 1

        if len(scores) == 0:
            return None

        var best_score = 0
        var best_subject = String("")
        var tie = False

        for k in scores.keys():
            var score = scores[k]
            if score > best_score:
                best_score = score
                best_subject = k
                tie = False
            elif score == best_score:
                tie = True

        if best_score > 0 and not tie:
            return best_subject
        return None

    @staticmethod
    def py_analyze_query(py_self: PythonObject, tokens_obj: PythonObject) raises -> PythonObject:
        var self_ptr = py_self.downcast_value_ptr[Self]()
        var n_tokens = len(tokens_obj)

        var stems = Python.import_module("builtins").list()
        var anchors = Python.import_module("builtins").list()
        var scores = Dict[String, Int]()

        for t_idx in range(n_tokens):
            var token = String(py=tokens_obj[t_idx])
            var token_len = token.byte_length()

            # Stem & anchor
            var stem_res = self_ptr[].token_stem_internal(token)
            var is_anc = self_ptr[].is_anchor_internal(token, stem_res.stem, stem_res.matched_kw)
            stems.append(stem_res.stem)
            anchors.append(is_anc)

            # Subject hint scoring
            var best_subj = String("")
            var best_len = 0
            for i in range(len(self_ptr[].all_keywords)):
                var kw = self_ptr[].all_keywords[i]
                var kw_len = kw.byte_length()
                var matches = token.startswith(kw) or (
                    token_len >= 4 and token_len >= kw_len - 2 and kw.startswith(token)
                )
                if matches and kw_len > best_len:
                    best_len = kw_len
                    best_subj = self_ptr[].subjects[self_ptr[].keyword_subject_idx[i]]
            if best_subj.byte_length() > 0:
                scores[best_subj] = scores.get(best_subj, 0) + 1

        var hint: PythonObject = None
        var best_score = 0
        var best_subject = String("")
        var tie = False

        for k in scores.keys():
            var score = scores[k]
            if score > best_score:
                best_score = score
                best_subject = k
                tie = False
            elif score == best_score:
                tie = True

        if best_score > 0 and not tie:
            hint = best_subject

        var result = Python.import_module("builtins").dict()
        result["subject_hint"] = hint
        result["stems"] = stems
        result["anchors"] = anchors
        return result
