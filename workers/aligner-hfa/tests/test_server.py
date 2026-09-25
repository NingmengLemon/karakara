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


def test_align_returns_object_for_a_single_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [("空", 300.0, 1400.0)])

    result = server.align(audio=_FakeUpload(), text="空", language="Japanese")

    assert not isinstance(result, list)
    assert [w.text for w in result.words] == ["空"]
    assert result.words[0].start_time == 0.3


def test_align_returns_array_for_multiple_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [("a", 0.0, 100.0)])

    result = server.align(
        audio=[_FakeUpload(), _FakeUpload()], text=["a", "b"], language="Chinese"
    )

    assert isinstance(result, list)
    assert len(result) == 2


def test_align_rejects_unsupported_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "align_one", lambda *_a, **_k: [])

    with pytest.raises(Exception, match="不支持的语言"):
        server.align(audio=_FakeUpload(), text="안녕", language="Korean")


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
    """与 qwen 服务同样的理由：阻塞推理不能跑在事件循环里。"""
    import inspect

    assert not inspect.iscoroutinefunction(server.align)


# --------------------------------------------------------------------------
# 5. 缺失依赖时的报错必须**可执行**
# --------------------------------------------------------------------------


def test_supported_languages_matches_the_alias_values() -> None:
    """与 qwen 服务同名端点；主程序侧的语言登记表靠它做防漂移检查。"""
    assert server.supported_languages() == sorted(
        set(languages.LANGUAGE_ALIASES.values())
    )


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
