"""HubertFA 对齐服务的逻辑测试（不需要模型、不需要 GPU）。

这些用例住在 worker 自己的 project 里，环境中有真的 fastapi / pykakasi / pypinyin，
所以不必再像以前那样用 stub 顶掉重量级依赖。唯一被替换的是 pykakasi 的**读音**：
那些用例考的是「给定确定的读音之后，音节规则对不对」，让它去猜汉字读音反而测不准
（会在读音库升级时红，而那与规则无关）。

盯的是最该盯的部分：

* 日文 kana → 音节键的规则（拗音合并、促音丢弃、长音重复前元音、助词发音）；
* 文本 → 片段（G2P）以及**按词典过滤**（上游 G2P 会静默丢词，不过滤就会整体错位）；
* TextGrid → 原文片段的聚合（单元的 `text` 必须是**原行文本的子串**，否则主程序的
  `_build_aligned_content` 映射不上）；
* `/align` 的响应契约（单文件 → 对象，多文件 → 数组）与不支持语言的 400。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from karakara_align_hfa import inference, languages, server, units

#: 注入的 pykakasi 读音（见模块 docstring）。
_CONVERSION: dict[str, list[dict[str, str]]] = {}


class _FakeKakasi:
    @staticmethod
    def convert(text: str) -> list[dict[str, str]]:
        return _CONVERSION.get(text, [{"orig": text, "hira": text}])


@pytest.fixture(autouse=True)
def _inject_kakasi(monkeypatch: pytest.MonkeyPatch) -> None:
    _CONVERSION.clear()
    monkeypatch.setattr(languages, "kakasi", _FakeKakasi)


def install_conversion(text: str, pairs: list[tuple[str, str]]) -> None:
    _CONVERSION[text] = [{"orig": original, "hira": hira} for original, hira in pairs]


@pytest.mark.parametrize(
    ("kana", "expected"),
    [
        ("そら", ["so", "ra"]),
        ("きゃく", ["kya", "ku"]),  # 拗音合并
        ("しゃしん", ["sha", "shi", "n"]),  # ん → n
        ("がっこう", ["ga", "ko", "u"]),  # 促音被丢弃（上游 ja/cl 的 bug）
        (
            "コーヒー",
            ["ko", "o", "hi", "i"],
        ),  # 长音 → 重复前一个元音（且片假名要归一化）
        ("を", ["wo"]),
        ("ちっちゃい", ["chi", "cha", "i"]),
        ("じゃあ", ["ja", "a"]),
        # 外来语的小写元音 → 与前一音节合成一个モーラ
        ("ヴァイオリン", ["va", "i", "o", "ri", "n"]),
        ("ファイト", ["fa", "i", "to"]),
        ("パーティー", ["pa", "a", "ti", "i"]),
        ("ウィスキー", ["wi", "su", "ki", "i"]),
        ("シェア", ["she", "a"]),
    ],
)
def test_kana_to_syllables(kana: str, expected: list[str]) -> None:
    assert languages.kana_to_syllables(kana) == expected


def test_kana_to_syllables_skips_non_kana() -> None:
    assert languages.kana_to_syllables("「あ」") == ["a"]


def test_kana_syllables_all_exist_in_the_shipped_dictionary() -> None:
    """规则产出的键必须都在真实词典里（词典缺键会被 G2P 静默丢弃）。"""
    dictionary = inference.HUBERTFA_ROOT / "japanese_dict_full.txt"
    if not dictionary.is_file():
        pytest.skip("本地没有 HubertFA 词典（models/ 不进仓库）")
    keys = {
        line.split("\t")[0].strip()
        for line in dictionary.read_text(encoding="utf-8").strip().split("\n")
        if "\t" in line
    }

    sample = "きゃくしゃしんがっこうコーヒーをちっちゃいじゃあヴァイオリンファイトパーティーウィスキーシェア"
    produced = languages.kana_to_syllables(sample)

    assert produced, "样例应当产出音节"
    assert set(produced) <= keys, f"词典里没有的键: {sorted(set(produced) - keys)}"


# --------------------------------------------------------------------------
# 2. 文本 → 片段（G2P）
# --------------------------------------------------------------------------


def test_split_ja_keeps_original_substrings() -> None:
    install_conversion("空の音", [("空", "そら"), ("の", "の"), ("音", "おと")])

    chunks = languages.split_ja("空の音")

    assert [chunk.text for chunk in chunks] == ["空", "の", "音"]
    assert chunks[0].syllables == ["so", "ra"]
    assert chunks[2].syllables == ["o", "to"]
    # 单元的 text 必须是原行文本的子串（主程序靠 text.find 定位）
    for chunk in chunks:
        assert chunk.text in "空の音"


def test_split_ja_uses_sung_pronunciation_for_particles() -> None:
    install_conversion("花は", [("花", "はな"), ("は", "は")])

    chunks = languages.split_ja("花は")

    assert chunks[-1].syllables == ["wa"]  # 助词 は 唱作 wa


def test_split_zh_is_per_character() -> None:
    chunks = languages.split_zh("风一下子")

    assert [chunk.text for chunk in chunks] == ["风", "一", "下", "子"]
    assert all(len(chunk.syllables) == 1 for chunk in chunks)
    assert chunks[0].syllables == ["feng"]


def test_split_en_is_per_word() -> None:
    chunks = languages.split_en("Hello, World!")

    assert [chunk.text for chunk in chunks] == ["Hello", "World"]
    assert [chunk.syllables for chunk in chunks] == [["hello"], ["world"]]


def test_g2p_drops_chunks_missing_from_the_dictionary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """词典里没有的音节必须**在送模型前**剔掉，否则音节数对不上、整体错位。"""
    (tmp_path / "japanese_dict_full.txt").write_text(
        "so\tso\nra\tra\nno\tno\n", encoding="utf-8"
    )
    # 词典路径由 languages 解析（它按值 import 了 HUBERTFA_ROOT），所以打在这里：
    # 打 inference 那份不会影响查词典。
    monkeypatch.setattr(languages, "HUBERTFA_ROOT", tmp_path)
    monkeypatch.setattr(languages, "_DICTIONARY_KEYS", {})
    install_conversion("空の音", [("空", "そら"), ("の", "の"), ("音", "おと")])

    chunks = languages.g2p("空の音", "ja")

    # 「音」= o + to 两个键都不在词典里 → 整块被丢弃；空/の 保留
    assert [chunk.text for chunk in chunks] == ["空", "の"]


# --------------------------------------------------------------------------
# 2b. 日文的片段粒度（word / char）
# --------------------------------------------------------------------------


def _install_dictionary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys: list[str]
) -> None:
    """把词典换成只含指定键的临时文件（粒度用例不关心真实词典）。"""
    (tmp_path / "japanese_dict_full.txt").write_text(
        "".join(f"{key}\t{key}\n" for key in keys), encoding="utf-8"
    )
    # 词典路径由 languages 解析（它按值 import 了 HUBERTFA_ROOT），所以打在这里。
    monkeypatch.setattr(languages, "HUBERTFA_ROOT", tmp_path)
    monkeypatch.setattr(languages, "_DICTIONARY_KEYS", {})


@pytest.mark.parametrize(
    ("original", "reading", "expected"),
    [
        # 纯假名：一个字一个モーラ，全切
        ("なんもねえ", "なんもねえ", ["な", "ん", "も", "ね", "え"]),
        # 一个汉字覆盖两个モーラ：文本切不开，整块保留
        ("俺", "おれ", ["俺"]),
        ("胸", "むね", ["胸"]),
        # 汉字 + 假名：按读音比例分配（終 = o，わ = wa）
        ("終わ", "おわ", ["終", "わ"]),
        ("殺す", "ころす", ["殺", "す"]),  # 殺 覆盖 ko + ro
        ("迷惑", "めいわく", ["迷", "惑"]),
        ("今日", "きょう", ["今", "日"]),
        # 促音不产出モーラ：词首并进后一个字符，词尾则整块保留
        ("ってる", "ってる", ["って", "る"]),
        ("笑っ", "わらっ", ["笑っ"]),
        # 拗音两个字符合成一个モーラ → 不切
        ("きょう", "きょう", ["きょ", "う"]),
        # 长音自成モーラ（占它自己那一格）
        ("コーヒー", "こーひー", ["コ", "ー", "ヒ", "ー"]),
        # 外来语小写元音与前一字符合成一个モーラ（切出来的仍是原文的片假名）
        ("ヴァイオリン", "ヴぁいおりん", ["ヴァ", "イ", "オ", "リ", "ン"]),
    ],
)
def test_char_pieces_have_known_answers(
    original: str, reading: str, expected: list[str]
) -> None:
    """逐字切分的已知答案。

    读数是直接喂进去的：这些用例考的是「给定读音之后切在哪」，让 pykakasi 去猜汉字
    读音反而测不准（读音库升级就会红，而那与切分规则无关）。
    """
    pieces = languages._split_to_chars(original, reading)

    assert [piece.text for piece in pieces] == expected


def test_char_pieces_never_invent_or_drop_syllables() -> None:
    """逐字切分必须严格是原片段的细分：音节一个不多、一个不少、顺序不变。"""
    for original, reading in [
        ("なんもねえ", "なんもねえ"),
        ("殺す", "ころす"),
        ("迷惑", "めいわく"),
        ("ってる", "ってる"),
        ("コーヒー", "こーひー"),
        ("ヴァイオリン", "ヴぁいおりん"),
    ]:
        pieces = languages._split_to_chars(original, reading)

        assert "".join(piece.text for piece in pieces) == original
        assert [s for piece in pieces for s in piece.syllables] == (
            languages.kana_to_syllables(reading)
        )


def test_morae_with_spans_agrees_with_kana_to_syllables() -> None:
    """带跨度版与原来的纯音节版必须是同一套规则（否则逐字会与 ``.lab`` 脱节）。"""
    sample = (
        "きゃくしゃしんがっこうコーヒーをちっちゃいじゃあ"
        "ヴァイオリンファイトパーティーウィスキーシェア"
    )

    assert languages.kana_to_syllables(sample) == [
        syllable for _, _, syllable in languages.morae_with_spans(sample)
    ]


def test_expansion_falls_back_instead_of_corrupting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """读数对不上时退回整块。

    这是整条改动的安全阀：细化的两条不变量（文本拼得回、音节序列不变）只要有一条
    不成立，宁可少切几刀，也不要交出一个会错位的产物。
    """
    without_reading = languages.G2PChunk(text="空", syllables=["so", "ra"])
    assert languages._expand_to_chars(without_reading) == [without_reading]

    unreadable = languages.G2PChunk(text="空", syllables=["so", "ra"], reading="??")
    assert languages._expand_to_chars(unreadable) == [unreadable]


def test_char_granularity_keeps_the_lab_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两种粒度下的音节序列必须逐字相同。

    这是「细化不影响对齐质量」的全部依据：``.lab`` 由音节序列拼成，序列不变就意味着
    模型看到的输入、耗时、边界全都一样，变的只是把モーラ归回哪一段。
    """
    _install_dictionary(tmp_path, monkeypatch, ["so", "ra", "no", "o", "to"])
    install_conversion("空の音", [("空", "そら"), ("の", "の"), ("音", "おと")])

    word = languages.g2p("空の音", "ja", ja_granularity="word")
    char = languages.g2p("空の音", "ja", ja_granularity="char")

    assert [s for chunk in word for s in chunk.syllables] == [
        s for chunk in char for s in chunk.syllables
    ]
    # 空 一个汉字两个モーラ，切不开；の / 音 各一个モーラ，各自一块
    assert [chunk.text for chunk in word] == ["空", "の", "音"]
    assert [chunk.text for chunk in char] == ["空", "の", "音"]


def test_char_granularity_splits_pure_kana(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_dictionary(tmp_path, monkeypatch, ["na", "n", "mo", "ne", "e"])
    install_conversion("なんもねえ", [("なんもねえ", "なんもねえ")])

    word = languages.g2p("なんもねえ", "ja", ja_granularity="word")
    char = languages.g2p("なんもねえ", "ja", ja_granularity="char")

    assert [chunk.text for chunk in word] == ["なんもねえ"]
    assert [chunk.text for chunk in char] == ["な", "ん", "も", "ね", "え"]


def test_default_granularity_is_what_the_constant_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不传粒度时用 ``DEFAULT_JA_GRANULARITY`` 那一档。

    karakara 侧的登记表也读这个常量做防漂移检查（它读的是模块里的字面量），所以这里把
    「``g2p`` 的默认参数确实用了它」也钉住：只改默认参数、不改常量的话，那条检查看不出来。
    """
    _install_dictionary(tmp_path, monkeypatch, ["na", "n", "mo", "ne", "e"])
    install_conversion("なんもねえ", [("なんもねえ", "なんもねえ")])

    default = languages.g2p("なんもねえ", "ja")
    explicit = languages.g2p(
        "なんもねえ", "ja", ja_granularity=languages.DEFAULT_JA_GRANULARITY
    )

    assert [chunk.text for chunk in default] == [chunk.text for chunk in explicit]


def test_granularity_only_affects_japanese(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中文本来就是逐字、英文的词典键是单词，这个开关对它们不该有任何影响。"""
    # 直接填词典缓存：三种语言的词典文件名各不相同，这里只关心键集合。
    monkeypatch.setattr(
        languages,
        "_DICTIONARY_KEYS",
        {"zh": {"feng", "yi", "xia", "zi"}, "en": {"hello"}},
    )

    for language, text in [("zh", "风一下子"), ("en", "hello")]:
        assert [
            c.text for c in languages.g2p(text, language, ja_granularity="char")
        ] == [c.text for c in languages.g2p(text, language, ja_granularity="word")]


def test_g2p_rejects_an_unknown_granularity() -> None:
    with pytest.raises(Exception, match="未知的日文粒度"):
        languages.g2p("そら", "ja", ja_granularity="mora")


# --------------------------------------------------------------------------
# 3. TextGrid → 原文片段的聚合
# --------------------------------------------------------------------------

TEXTGRID = """File type = "ooTextFile"
Object class = "TextGrid"

xmin = 0
xmax = 4.0
tiers? <exists>
size = 2
item []:
\titem [1]:
\t\tclass = "IntervalTier"
\t\tname = "words"
\t\txmin = 0.0
\t\txmax = 4.0
\t\tintervals: size = 6
\t\t\tintervals [1]:
\t\t\t\txmin = 0.0
\t\t\t\txmax = 0.3
\t\t\t\ttext = "SP"
\t\t\tintervals [2]:
\t\t\t\txmin = 0.3
\t\t\t\txmax = 1.0
\t\t\t\ttext = "so"
\t\t\tintervals [3]:
\t\t\t\txmin = 1.0
\t\t\t\txmax = 1.4
\t\t\t\ttext = "ra"
\t\t\tintervals [4]:
\t\t\t\txmin = 1.4
\t\t\t\txmax = 1.6
\t\t\t\ttext = "AP"
\t\t\tintervals [5]:
\t\t\t\txmin = 1.6
\t\t\t\txmax = 2.2
\t\t\t\ttext = "no"
\t\t\tintervals [6]:
\t\t\t\txmin = 2.2
\t\t\t\txmax = 4.0
\t\t\t\ttext = "o"
\t\titem [2]:
\t\tclass = "IntervalTier"
\t\tname = "phones"
\t\txmin = 0.0
\t\txmax = 4.0
\t\tintervals: size = 1
"""


def test_parse_textgrid_reads_intervals(tmp_path: Path) -> None:
    path = tmp_path / "x.TextGrid"
    path.write_text(TEXTGRID, encoding="utf-8")

    tiers = units.parse_textgrid(path)

    assert [label for _, _, label in tiers["words"]][:3] == ["SP", "so", "ra"]
    assert tiers["words"][2] == (1.0, 1.4, "ra")


def test_build_units_aggregates_morae_into_chunks(tmp_path: Path) -> None:
    path = tmp_path / "x.TextGrid"
    path.write_text(TEXTGRID, encoding="utf-8")
    tiers = units.parse_textgrid(path)

    chunks = [
        languages.G2PChunk(text="空", syllables=["so", "ra"]),
        languages.G2PChunk(text="の", syllables=["no"]),
        languages.G2PChunk(text="音", syllables=["o"]),
    ]

    built = units.build_units(chunks, tiers)

    # 空 = so+ra → 覆盖两个モーラ；静音/呼吸（SP/AP）不占位
    assert built == [
        ("空", 300.0, 1400.0),
        ("の", 1600.0, 2200.0),
        ("音", 2200.0, 4000.0),
    ]


# --------------------------------------------------------------------------
# 4. /align 契约
# --------------------------------------------------------------------------


class _FakeUpload:
    def __init__(self, payload: bytes = b"RIFF") -> None:
        import io

        self.filename = "clip.wav"
        self.file = io.BytesIO(payload)


def _align(**kwargs: object) -> object:
    """直接调路由函数，并把表单默认值补齐。

    真 fastapi 的 ``Form(...)`` 默认值只在 HTTP 那一层被解析，直接调函数拿到的是
    ``Form`` 对象本身。所以这里显式给全，理由只写这一处。
    """
    kwargs.setdefault("language", "Chinese")
    kwargs.setdefault("ja_granularity", "word")
    return server.align(**kwargs)


def test_align_returns_object_for_a_single_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [("空", 300.0, 1400.0)])

    result = _align(audio=_FakeUpload(), text="空", language="Japanese")

    assert not isinstance(result, list)
    assert [w.text for w in result.words] == ["空"]
    assert result.words[0].start_time == 0.3


def test_align_returns_array_for_multiple_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [("a", 0.0, 100.0)])

    result = _align(audio=[_FakeUpload(), _FakeUpload()], text=["a", "b"])

    assert isinstance(result, list)
    assert len(result) == 2


def test_align_rejects_unsupported_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [])

    with pytest.raises(Exception, match="不支持的语言"):
        _align(audio=_FakeUpload(), text="안녕", language="Korean")


def test_align_forwards_the_granularity(monkeypatch: pytest.MonkeyPatch) -> None:
    """粒度必须真的传到推理层，而不是收下就丢。"""
    seen: dict[str, str] = {}

    def fake_align_one(
        _audio: bytes, _text: str, _language: str, *, ja_granularity: str
    ) -> list[tuple[str, float, float]]:
        seen["granularity"] = ja_granularity
        return [("空", 0.0, 100.0)]

    monkeypatch.setattr(server, "align_one", fake_align_one)

    _align(audio=_FakeUpload(), text="空", language="Japanese", ja_granularity="char")

    assert seen["granularity"] == "char"


def test_align_rejects_an_unknown_granularity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [])

    with pytest.raises(Exception, match="未知的日文粒度"):
        _align(
            audio=_FakeUpload(), text="空", language="Japanese", ja_granularity="mora"
        )


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("Chinese", "zh"),
        ("chinese", "zh"),
        ("zh", "zh"),
        ("Japanese", "ja"),
        ("JA", "ja"),
        ("English", "en"),
    ],
)
def test_language_aliases(given: str, expected: str) -> None:
    assert languages.LANGUAGE_ALIASES[given.strip().lower()] == expected


def test_endpoint_is_sync() -> None:
    """与阻塞推理同样的理由：不能跑在事件循环里。"""
    import inspect

    assert not inspect.iscoroutinefunction(server.align)


# --------------------------------------------------------------------------
# 5. 缺失依赖时的报错必须**可执行**
# --------------------------------------------------------------------------


def test_v1_health_and_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KARAKARA_NODE_TOKEN", raising=False)
    monkeypatch.setattr(server, "HUBERTFA_ROOT", tmp_path)
    with TestClient(server.app) as client:
        health = client.get("/v1/health")
        assert health.status_code == 200
        assert health.json()["capability"] == "aligner"

        info = client.post("/v1/info", json={})
        assert info.status_code == 200
        payload = info.json()
        assert payload["protocol"] == 1
        assert payload["capability"] == "aligner"
        assert payload["model_available"] is False
        assert payload["missing"] == ["model.onnx"]

        (tmp_path / "model.onnx").write_bytes(b"stub")
        info = client.post("/v1/info", json={})
        assert info.json()["model_available"] is True


def test_align_errors_use_the_error_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KARAKARA_NODE_TOKEN", raising=False)
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [])
    with TestClient(server.app) as client:
        response = client.post(
            "/v1/align",
            files={"audio": ("clip.wav", b"RIFF", "audio/wav")},
            data={"text": "안녕", "language": "Korean"},
        )
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "invalid_request"
        assert "不支持的语言" in error["message"]


def test_node_token_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARAKARA_NODE_TOKEN", "secret")
    with TestClient(server.app) as client:
        assert client.get("/v1/health").status_code == 401
        assert (
            client.get(
                "/v1/health", headers={"Authorization": "Bearer secret"}
            ).status_code
            == 200
        )


def test_supported_languages_matches_the_alias_values() -> None:
    """主程序侧的语言登记表靠它做防漂移检查。"""
    assert server._supported_languages() == sorted(
        set(languages.LANGUAGE_ALIASES.values())
    )


def test_preload_failure_returns_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from karakara_align_hfa import __main__ as entry

    def fail() -> None:
        raise RuntimeError("model missing")

    monkeypatch.setattr(entry, "_load_inference", fail)

    assert entry.main(["--preload"]) == 1


def test_missing_model_reports_where_to_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inference, "HUBERTFA_ROOT", tmp_path)
    monkeypatch.setattr(inference, "_inference", None)

    with pytest.raises(Exception, match=r"SOURCE\.md"):
        inference._load_inference()


def test_missing_upstream_code_reports_the_submodule_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上游代码是 git submodule，没初始化时必须直接给出补救命令。

    回归：此前上游代码是 `models/.../upstream/` 里的 zip 快照，报错只说"模型/代码
    不存在"；现在两者分开报，代码缺失这条给出 `git submodule update --init`。
    """
    (tmp_path / "model.onnx").write_bytes(b"stub")
    monkeypatch.setattr(inference, "HUBERTFA_ROOT", tmp_path)
    monkeypatch.setattr(inference, "HUBERTFA_CODE", tmp_path / "nope")
    monkeypatch.setattr(inference, "_inference", None)

    with pytest.raises(Exception, match=r"git submodule update --init"):
        inference._load_inference()


def test_validation_error_uses_unified_error_envelope() -> None:
    """缺必填字段触发 422 时返回统一节点错误信封，而非 FastAPI 默认 detail。"""
    from fastapi.testclient import TestClient

    with TestClient(server.app) as client:
        response = client.post("/v1/align", data={})
        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "invalid_request"
        assert body["error"]["retryable"] is False


def test_hubertfa_root_honors_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from karakara_align_hfa.paths import hubertfa_root

    monkeypatch.setenv("KARAKARA_ALIGNER_MODEL_DIR", str(tmp_path))
    assert hubertfa_root() == tmp_path

    monkeypatch.setenv("KARAKARA_ALIGNER_MODEL_DIR", "   ")
    assert hubertfa_root().parts[-3:] == ("models", "aligner", "HubertFA")

    monkeypatch.delenv("KARAKARA_ALIGNER_MODEL_DIR", raising=False)
    assert hubertfa_root().parts[-3:] == ("models", "aligner", "HubertFA")
