from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from karakara_app.dialogs.preferences import PreferencesDialog
from karakara_app.model import History, LyricLine, LyricTrack, Project, Word
from karakara_app.preferences import Preferences
from karakara_app.ui.main_window import MainWindow
from karakara_app.ui.snapping import (
    SnapConfig,
    SnapTarget,
    snap_block_delta,
    snap_line_boundary,
    snap_playhead,
    snap_word_boundary,
)
from karakara_app.ui.timeline import RULER_H, TimelineWidget
from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication


def _sample_project() -> Project:
    track1 = LyricTrack(
        id="t1",
        name="Main",
        lines=[
            LyricLine(
                id="l1",
                start_ms=1000.0,
                end_ms=3000.0,
                text="ab",
                words=[
                    Word(id="w1", start_ms=1000.0, end_ms=1800.0, text="a"),
                    Word(id="w2", start_ms=2000.0, end_ms=3000.0, text="b"),
                ],
            ),
            LyricLine(
                id="l2",
                start_ms=4000.0,
                end_ms=6000.0,
                text="cd",
            ),
            LyricLine(
                id="l3",
                start_ms=7000.0,
                end_ms=9000.0,
                text="ef",
            ),
        ],
    )
    track2 = LyricTrack(
        id="t2",
        name="Harmony",
        lines=[
            LyricLine(
                id="l4",
                start_ms=3500.0,
                end_ms=5500.0,
                text="gh",
            )
        ],
    )
    return Project(title="Snap Test", audio_tracks=[], lyric_tracks=[track1, track2])


def _mouse_event(
    event_type: QEvent.Type,
    pos: QPointF,
    *,
    button: Qt.MouseButton = Qt.MouseButton.LeftButton,
    buttons: Qt.MouseButton = Qt.MouseButton.LeftButton,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    return QMouseEvent(event_type, pos, pos, button, buttons, modifiers)


# ------------------------------------------------------------------ pure math


def test_snap_playhead_respects_toggle_lod_and_bypass() -> None:
    project = _sample_project()
    # 默认配置 playhead_to_blocks=False：不吸附
    default_cfg = SnapConfig()
    res = snap_playhead(
        1805.0, project, config=default_cfg, ms_per_px=10.0, words_visible=True
    )
    assert res.snapped_ms == 1805.0
    assert res.target is None

    # 开启 playhead_to_blocks：词级可见时吸附到词边界 1800.0
    cfg = SnapConfig(playhead_to_blocks=True, threshold_px=8.0)
    res_word = snap_playhead(
        1840.0, project, config=cfg, ms_per_px=10.0, words_visible=True
    )
    assert res_word.snapped_ms == 1800.0
    assert res_word.target is not None and res_word.target.source == "block"

    # 词级不可见时只吸附到行边界，不吸附到不可见的词边界 1800.0
    res_no_words = snap_playhead(
        1840.0, project, config=cfg, ms_per_px=10.0, words_visible=False
    )
    assert res_no_words.snapped_ms == 1840.0
    assert res_no_words.target is None

    # Alt bypass 临时禁用
    res_bypass = snap_playhead(
        1805.0, project, config=cfg, ms_per_px=10.0, words_visible=True, bypass=True
    )
    assert res_bypass.snapped_ms == 1805.0
    assert res_bypass.target is None

    # 总开关关闭时全部禁用
    res_off = snap_playhead(
        1805.0,
        project,
        config=replace(cfg, enabled=False),
        ms_per_px=10.0,
        words_visible=True,
    )
    assert res_off.snapped_ms == 1805.0
    assert res_off.target is None


def test_snap_line_boundary_prefers_playhead_on_tie_and_skips_same_track_starts() -> (
    None
):
    project = _sample_project()
    track1 = project.lyric_tracks[0]
    line2 = track1.lines[1]
    cfg = SnapConfig(
        enabled=True,
        block_to_playhead=True,
        block_to_blocks=True,
        threshold_px=8.0,
    )

    # 拖 line2.start 到接近 line1.end (3000) 且播放头也在 3000：等距时优先 playhead
    res = snap_line_boundary(
        3040.0,
        project,
        track1,
        line2,
        edge="start",
        playhead_ms=3000.0,
        min_ms=0.0,
        max_ms=5999.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res.snapped_ms == 3000.0
    assert res.target is not None and res.target.source == "playhead"

    # 拖 line2.start 接近同轨 line1.start (1000)：不吸附到同轨起点（避免重复起点）
    res_same_start = snap_line_boundary(
        1030.0,
        project,
        track1,
        line2,
        edge="start",
        playhead_ms=0.0,
        min_ms=0.0,
        max_ms=5999.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_same_start.snapped_ms == 1030.0
    assert res_same_start.target is None

    # 拖 line2.start 接近另一轨 line4.start (3500)：跨轨允许吸附
    res_other_track = snap_line_boundary(
        3530.0,
        project,
        track1,
        line2,
        edge="start",
        playhead_ms=0.0,
        min_ms=0.0,
        max_ms=5999.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_other_track.snapped_ms == 3500.0
    assert (
        res_other_track.target is not None and res_other_track.target.source == "block"
    )

    # 仅开 block_to_playhead、关 block_to_blocks 时不吸附到 line4.start
    res_only_ph = snap_line_boundary(
        3530.0,
        project,
        track1,
        line2,
        edge="start",
        playhead_ms=0.0,
        min_ms=0.0,
        max_ms=5999.0,
        config=replace(cfg, block_to_blocks=False),
        ms_per_px=10.0,
    )
    assert res_only_ph.snapped_ms == 3530.0
    assert res_only_ph.target is None


def test_snap_word_boundary_respects_bounds_and_neighbors() -> None:
    project = _sample_project()
    line1 = project.lyric_tracks[0].lines[0]
    cfg = SnapConfig(enabled=True, block_to_playhead=True, block_to_blocks=True)

    # 拖 w2.start 接近 w1.end (1800)
    res = snap_word_boundary(
        1840.0,
        project,
        line1,
        "w2",
        playhead_ms=0.0,
        min_ms=1000.0,
        max_ms=2999.0,
        config=cfg,
        ms_per_px=10.0,
        words_visible=True,
    )
    assert res.snapped_ms == 1800.0
    assert res.target is not None and res.target.time_ms == 1800.0

    # 目标在约束区间之外（playhead=500 < line.start_ms=1000）不吸附
    res_oob = snap_word_boundary(
        1020.0,
        project,
        line1,
        "w1",
        playhead_ms=980.0,
        min_ms=1000.0,
        max_ms=1799.0,
        config=replace(cfg, block_to_blocks=False),
        ms_per_px=10.0,
        words_visible=True,
    )
    assert res_oob.snapped_ms == 1020.0
    assert res_oob.target is None


def test_snap_block_delta_snaps_either_outer_edge_and_excludes_self() -> None:
    project = _sample_project()
    cfg = SnapConfig(enabled=True, block_to_playhead=True, block_to_blocks=True)

    # 移动 l2 [4000, 6000]，尾边界 raw_end=6960 接近 l3.start=7000 -> delta=+1000
    res_end = snap_block_delta(
        960.0,
        project,
        anchor_edges_ms=(4000.0, 6000.0),
        moved_line_starts=(("t1", 4000.0),),
        exclude_line_ids=frozenset({"l2"}),
        min_delta_ms=-4000.0,
        playhead_ms=0.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_end.delta_ms == 1000.0
    assert res_end.target is not None and res_end.target.time_ms == 7000.0

    # 移动多选组 (l1, l2) 外边界 [1000, 6000]，首边界 raw_start=1460 接近 playhead=1500
    res_group = snap_block_delta(
        460.0,
        project,
        anchor_edges_ms=(1000.0, 6000.0),
        moved_line_starts=(("t1", 1000.0), ("t1", 4000.0)),
        exclude_line_ids=frozenset({"l1", "l2"}),
        min_delta_ms=-1000.0,
        playhead_ms=1500.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_group.delta_ms == 500.0
    assert res_group.target is not None and res_group.target.source == "playhead"


def test_snap_unclamped_distance_allows_reaching_zero_and_avoids_duplicate_starts() -> (
    None
):
    project = _sample_project()
    cfg = SnapConfig(
        enabled=True,
        block_to_playhead=True,
        block_to_blocks=True,
        playhead_to_blocks=True,
        threshold_px=8.0,
    )

    # 1) 拖过 0.0 足够远时不被 40ms 处的播放头拉回，能稳稳落到 0.0
    res_zero = snap_block_delta(
        -5000.0,
        project,
        anchor_edges_ms=(1000.0, 3000.0),
        moved_line_starts=(("t1", 1000.0),),
        exclude_line_ids=frozenset({"l1"}),
        min_delta_ms=-1000.0,
        playhead_ms=40.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_zero.delta_ms == -1000.0
    assert res_zero.target is None

    # 2) 等长行 l1 [1000,3000] 向右拖接近 l2 [4000,6000]：
    #    若尾边界吸附到 l2.end=6000，则 l1.start=4000 与 l2.start 冲突，必须被拒绝
    res_dup_body = snap_block_delta(
        2980.0,
        project,
        anchor_edges_ms=(1000.0, 3000.0),
        moved_line_starts=(("t1", 1000.0),),
        exclude_line_ids=frozenset({"l1"}),
        min_delta_ms=-1000.0,
        playhead_ms=0.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_dup_body.delta_ms == 2980.0
    assert res_dup_body.target is None

    # 3) 播放头正好停在同轨 l1.start=1000 上，拖 l2.start 接近 1000 时不能吸附到重复起点
    track1 = project.lyric_tracks[0]
    line2 = track1.lines[1]
    res_dup_ph = snap_line_boundary(
        1030.0,
        project,
        track1,
        line2,
        edge="start",
        playhead_ms=1000.0,
        min_ms=0.0,
        max_ms=5999.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_dup_ph.snapped_ms == 1030.0
    assert res_dup_ph.target is None

    # 4) edge="end" 正常吸附到下一行起点 l3.start=7000
    res_end_edge = snap_line_boundary(
        6960.0,
        project,
        track1,
        line2,
        edge="end",
        playhead_ms=0.0,
        min_ms=4001.0,
        max_ms=10_000.0,
        config=cfg,
        ms_per_px=10.0,
    )
    assert res_end_edge.snapped_ms == 7000.0
    assert res_end_edge.target is not None and res_end_edge.target.time_ms == 7000.0


# --------------------------------------------------------------- widget / UI


def _make_timeline(qapp: QApplication) -> TimelineWidget:
    del qapp
    project = _sample_project()
    widget = TimelineWidget(project, History())
    widget.resize(1168, 480)  # 内容区宽 1000px
    widget.view_start_ms = 0.0
    widget.view_end_ms = 10_000.0  # 10 ms/px -> 8px 阈值 = 80ms
    widget.refresh()
    return widget


def test_timeline_ruler_drag_snaps_only_when_playhead_snap_enabled(
    qapp: QApplication,
) -> None:
    widget = _make_timeline(qapp)
    seeks: list[float] = []
    widget.seek_requested.connect(seeks.append)

    # 默认 playhead_to_blocks=False：不吸附
    x_near_l2 = widget.ms_to_x(4040.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(x_near_l2, RULER_H / 2))
    )
    assert abs(seeks[-1] - 4040.0) < 1.0
    assert widget._snap_guide is None
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(x_near_l2, RULER_H / 2),
            buttons=Qt.MouseButton.NoButton,
        )
    )

    # 开启 playhead_to_blocks=True：吸附到 l2.start_ms=4000 并显示辅助线
    widget.set_preferences(replace(widget.preferences, snap_playhead_to_blocks=True))
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(x_near_l2, RULER_H / 2))
    )
    assert seeks[-1] == 4000.0
    assert widget._snap_guide is not None and widget._snap_guide.time_ms == 4000.0

    # 拖动中按住 Alt 临时禁用吸附
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(x_near_l2, RULER_H / 2),
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    assert abs(seeks[-1] - 4040.0) < 1.0
    assert widget._snap_guide is None

    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(x_near_l2, RULER_H / 2),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget._snap_guide is None


def test_timeline_line_body_and_edge_drag_snap_without_word_drift(
    qapp: QApplication,
) -> None:
    widget = _make_timeline(qapp)
    widget.set_playhead(3500.0)
    track_view = next(t for t in widget.tracks if t.kind == "lyric" and t.index == 0)
    y_mid = track_view.y + track_view.height / 2

    # 1) 拖动 l1 [1000, 3000]（带词 w1 [1000,1800], w2 [2000,3000]）的块体（点在两词间隙 1900）向右移动 460ms：
    #    尾边界 raw_end=3460 吸附到 playhead=3500 -> delta=+500 -> l1=[1500,3500]
    press_x = widget.ms_to_x(1900.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(press_x, y_mid))
    )
    # 多次 mouseMove 验证不会产生词时间二次漂移
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(widget.ms_to_x(2100.0), y_mid))
    )
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(widget.ms_to_x(2360.0), y_mid))
    )
    assert widget._snap_guide is not None and widget._snap_guide.time_ms == 3500.0
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(widget.ms_to_x(2360.0), y_mid),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    l1 = widget.project.lyric_tracks[0].lines[0]
    assert l1.start_ms == 1500.0
    assert l1.end_ms == 3500.0
    assert [(w.start_ms, w.end_ms) for w in l1.words] == [
        (1500.0, 2300.0),
        (2500.0, 3500.0),
    ]
    assert widget._snap_guide is None

    # 2) 拖动 l2 [4000, 6000] 左边界贴近 l1.end_ms=3500
    l2_start_x = widget.ms_to_x(4000.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(l2_start_x, y_mid))
    )
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(widget.ms_to_x(3540.0), y_mid))
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(widget.ms_to_x(3540.0), y_mid),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    l2 = widget.project.lyric_tracks[0].lines[1]
    assert l2.start_ms == 3500.0

    # 3) 拖动 l2 右边界（edge="end"）贴近 l3.start_ms=7000，且按住 Alt 可临时绕过吸附
    l2_end_x = widget.ms_to_x(6000.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(l2_end_x, y_mid))
    )
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(widget.ms_to_x(6960.0), y_mid),
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    assert widget._snap_guide is None
    assert abs(l2.end_ms - 6960.0) < 1.0
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(widget.ms_to_x(6960.0), y_mid))
    )
    assert widget._snap_guide is not None and widget._snap_guide.time_ms == 7000.0
    assert l2.end_ms == 7000.0
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(widget.ms_to_x(6960.0), y_mid),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert l2.end_ms == 7000.0

    # 4) 撤销两次后恢复 l1 原始词与行区间
    widget.history.undo(widget.project)
    widget.history.undo(widget.project)
    widget.history.undo(widget.project)
    restored_l1 = widget.project.lyric_tracks[0].lines[0]
    assert (restored_l1.start_ms, restored_l1.end_ms) == (1000.0, 3000.0)
    assert [(w.start_ms, w.end_ms) for w in restored_l1.words] == [
        (1000.0, 1800.0),
        (2000.0, 3000.0),
    ]


def test_timeline_word_boundary_and_multi_drag_snap(qapp: QApplication) -> None:
    widget = _make_timeline(qapp)
    widget.set_playhead(2500.0)
    track_view = next(t for t in widget.tracks if t.kind == "lyric" and t.index == 0)
    y_mid = track_view.y + track_view.height / 2

    # 1) 拖 w1 [1000, 1800] 右边界贴近 w2.start_ms=2000（ms_per_px=10 <= word_lod=40）
    w1_end_x = widget.ms_to_x(1800.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(w1_end_x, y_mid))
    )
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(widget.ms_to_x(1960.0), y_mid))
    )
    assert widget._snap_guide is not None and widget._snap_guide.time_ms == 2000.0
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(widget.ms_to_x(1960.0), y_mid),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget.project.lyric_tracks[0].lines[0].words[0].end_ms == 2000.0

    # 2) 多选 l1 [1000, 3000] 与 l2 [4000, 6000]，整体向右拖 960ms -> 尾边界 6960 吸附到 l3.start=7000
    widget.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
    press_x = widget.ms_to_x(4500.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(press_x, y_mid))
    )
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(widget.ms_to_x(5460.0), y_mid))
    )
    assert widget._snap_guide is not None and widget._snap_guide.time_ms == 7000.0
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(widget.ms_to_x(5460.0), y_mid),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget.project.lyric_tracks[0].lines[0].start_ms == 2000.0
    assert widget.project.lyric_tracks[0].lines[1].end_ms == 7000.0
    assert widget._snap_guide is None


def test_main_window_snap_toggles_persist_and_preferences_dialog_preserves_them(
    qapp: QApplication, tmp_path: Path
) -> None:
    del qapp
    win = MainWindow()
    try:
        ini = str(tmp_path / "snap.ini")
        win._settings = QSettings(ini, QSettings.Format.IniFormat)
        win.preferences = Preferences()
        win._sync_snap_actions()

        assert win.action_snap.isChecked() is True
        assert win.action_snap_block_to_playhead.isChecked() is True
        assert win.action_snap_block_to_blocks.isChecked() is True
        assert win.action_snap_playhead_to_blocks.isChecked() is False

        win.action_snap_playhead_to_blocks.trigger()
        win.action_snap.trigger()

        reloaded = Preferences.load(QSettings(ini, QSettings.Format.IniFormat))
        assert reloaded.snap_enabled is False
        assert reloaded.snap_playhead_to_blocks is True

        # 打开 PreferencesDialog 调整 snap_threshold，不能冲掉工具栏上的 4 个布尔开关
        dlg = PreferencesDialog(preferences=reloaded)
        dlg.snap_threshold.setValue(12.0)
        saved = dlg.preferences()
        assert saved.snap_threshold_px == 12.0
        assert saved.snap_enabled is False
        assert saved.snap_playhead_to_blocks is True
        assert saved.snap_block_to_playhead is True
        assert saved.snap_block_to_blocks is True

        # 语言切换时重译 4 个吸附动作与 tooltip
        win.set_ui_language("en")
        assert win.action_snap.text() == "Snap"
        assert "Alt" in win.action_snap.toolTip()
        win.set_ui_language("zh")
        assert win.action_snap.text() == "吸附"
        assert "Alt" in win.action_snap.toolTip()
    finally:
        win.close()


def test_snap_preferences_clamping_and_guide_painting_smoke(
    qapp: QApplication, tmp_path: Path
) -> None:
    ini = QSettings(str(tmp_path / "clamp.ini"), QSettings.Format.IniFormat)
    ini.setValue("preferences/snap_threshold_px", 100.0)
    ini.setValue("preferences/snap_block_to_playhead", False)
    ini.setValue("preferences/snap_block_to_blocks", False)
    loaded_hi = Preferences.load(ini)
    assert loaded_hi.snap_threshold_px == 30.0
    assert loaded_hi.snap_block_to_playhead is False
    assert loaded_hi.snap_block_to_blocks is False

    ini.setValue("preferences/snap_threshold_px", 0.5)
    assert Preferences.load(ini).snap_threshold_px == 2.0
    ini.setValue("preferences/snap_threshold_px", "bad")
    assert Preferences.load(ini).snap_threshold_px == Preferences().snap_threshold_px

    # 覆盖 _paint_snap_guide 视窗内与视窗外（早于左边界/晚于右边界）渲染路径
    widget = _make_timeline(qapp)
    for target_ms in (3500.0, -500.0, 20_000.0):
        widget._snap_guide = SnapTarget(target_ms, "playhead")
        pixmap = widget.grab()
        assert not pixmap.isNull()
    widget._snap_guide = None
