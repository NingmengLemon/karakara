from __future__ import annotations

from karakara_app.i18n import set_language, tr
from karakara_app.model import (
    AudioTrack,
    History,
    LyricLine,
    LyricTrack,
    Project,
    ReplaceLinesCommand,
    Word,
)
from karakara_app.preferences import Preferences
from karakara_app.theme import ACCENT, LOCKED
from karakara_app.ui.inspector import InspectorPanel
from karakara_app.ui.main_window import MainWindow
from karakara_app.ui.timeline import (
    HEADER_W,
    RULER_H,
    TRACK_MIN_H,
    WORD_BOTTOM_PAD_Y,
    ContextMenuRequest,
    Selection,
    TimelineWidget,
)
from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFocusEvent,
    QMouseEvent,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication


def _mouse_event(
    event_type: QEvent.Type,
    pos: QPointF,
    *,
    button: Qt.MouseButton = Qt.MouseButton.LeftButton,
    buttons: Qt.MouseButton = Qt.MouseButton.LeftButton,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    return QMouseEvent(event_type, pos, pos, button, buttons, modifiers)


def _hover(widget: TimelineWidget, x: float, y: float) -> None:
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(x, y),
            button=Qt.MouseButton.NoButton,
            buttons=Qt.MouseButton.NoButton,
        )
    )


def _drag_horizontal(
    widget: TimelineWidget,
    start_x: float,
    end_x: float,
    y: float,
    *,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.AltModifier,
) -> None:
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(start_x, y))
    )
    widget.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(end_x, y), modifiers=modifiers)
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(end_x, y),
            buttons=Qt.MouseButton.NoButton,
        )
    )


def _middle_event(event_type: QEvent.Type, pos: QPointF) -> QMouseEvent:
    button = (
        Qt.MouseButton.NoButton
        if event_type == QEvent.Type.MouseMove
        else Qt.MouseButton.MiddleButton
    )
    buttons = (
        Qt.MouseButton.NoButton
        if event_type == QEvent.Type.MouseButtonRelease
        else Qt.MouseButton.MiddleButton
    )
    return _mouse_event(event_type, pos, button=button, buttons=buttons)


def _wheel_event(
    pos: QPointF,
    angle_y: int,
    *,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QWheelEvent:
    return QWheelEvent(
        pos,
        pos,
        QPoint(0, 0),
        QPoint(0, angle_y),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def _adjacent_project() -> Project:
    track = LyricTrack(
        id="t1",
        name="Main",
        lines=[
            LyricLine(
                id="l1",
                start_ms=1000.0,
                end_ms=3000.0,
                text="ab",
                words=[
                    Word(id="w1", start_ms=1000.0, end_ms=2000.0, text="a"),
                    Word(id="w2", start_ms=2000.0, end_ms=3000.0, text="b"),
                ],
            ),
            LyricLine(
                id="l2",
                start_ms=3000.0,
                end_ms=5000.0,
                text="cd",
            ),
            LyricLine(
                id="l3",
                start_ms=6000.0,
                end_ms=6080.0,
                text="x",
            ),
        ],
    )
    return Project(title="Adjacent Test", audio_tracks=[], lyric_tracks=[track])


def _menu_project() -> Project:
    return Project(
        title="Menu Test",
        audio_tracks=[
            AudioTrack(id="a1", name="Mix", path="mix.wav"),
            AudioTrack(id="g1", name="Stems", path="", is_group=True),
            AudioTrack(
                id="c1",
                name="Vocals",
                path="vocals.wav",
                parent_id="g1",
                stem_type="vocals",
            ),
        ],
        lyric_tracks=[
            LyricTrack(
                id="t1",
                name="Main",
                lines=[
                    LyricLine(
                        id="l1",
                        start_ms=1000.0,
                        end_ms=3000.0,
                        text="ab",
                        words=[
                            Word(id="w1", start_ms=1000.0, end_ms=2000.0, text="a"),
                            Word(id="w2", start_ms=2000.0, end_ms=3000.0, text="b"),
                        ],
                    ),
                    LyricLine(id="l2", start_ms=4000.0, end_ms=6000.0, text="cd"),
                    LyricLine(id="l3", start_ms=6500.0, end_ms=7500.0, text="ef"),
                ],
            )
        ],
    )


# --------------------------------------------------- adjacent edge hit-testing


def test_adjacent_line_and_word_edge_hit_testing(qapp: QApplication) -> None:
    del qapp
    widget = TimelineWidget(_adjacent_project(), History())
    widget.set_preferences(Preferences())
    widget.resize(1168, 400)  # 内容区 1000px -> 10 ms/px
    widget.view_start_ms = 0.0
    widget.view_end_ms = 10_000.0
    widget.refresh()
    track_view = widget.tracks[0]
    bands = widget._lyric_vertical_bands(track_view)
    y_line_header = (bands.block_top + bands.word_top) / 2
    y_word = (bands.word_top + bands.word_bottom) / 2
    assert bands.word_bottom < bands.block_bottom

    seam_x = widget.ms_to_x(3000.0)
    # 行顶文字条：接缝左侧 2px -> 左侧行 l1 的右边界；右侧 2px -> 右侧行 l2 的左边界
    hit_left = widget._hit_test(seam_x - 2.0, y_line_header)
    assert isinstance(hit_left, Selection)
    assert (hit_left.line_id, hit_left.word_id, hit_left.edge) == ("l1", None, "end")

    hit_right = widget._hit_test(seam_x + 2.0, y_line_header)
    assert isinstance(hit_right, Selection)
    assert (hit_right.line_id, hit_right.word_id, hit_right.edge) == (
        "l2",
        None,
        "start",
    )

    # 恰好压在正中接缝像素（行顶文字条）：优先已选中行
    widget.select_line("l2")
    hit_center_l2 = widget._hit_test(seam_x, y_line_header)
    assert isinstance(hit_center_l2, Selection)
    assert (hit_center_l2.line_id, hit_center_l2.word_id, hit_center_l2.edge) == (
        "l2",
        None,
        "start",
    )

    widget.select_line("l1")
    hit_center_l1 = widget._hit_test(seam_x, y_line_header)
    assert isinstance(hit_center_l1, Selection)
    assert (hit_center_l1.line_id, hit_center_l1.word_id, hit_center_l1.edge) == (
        "l1",
        None,
        "end",
    )

    # 相邻词 w1 [1000,2000] 与 w2 [2000,3000] 接缝在词条带同理
    word_seam_x = widget.ms_to_x(2000.0)
    hit_w_left = widget._hit_test(word_seam_x - 2.0, y_word)
    assert isinstance(hit_w_left, Selection)
    assert (hit_w_left.word_id, hit_w_left.edge) == ("w1", "end")

    hit_w_right = widget._hit_test(word_seam_x + 2.0, y_word)
    assert isinstance(hit_w_right, Selection)
    assert (hit_w_right.word_id, hit_w_right.edge) == ("w2", "start")

    widget.select_word("l1", "w2")
    hit_w_center = widget._hit_test(word_seam_x, y_word)
    assert isinstance(hit_w_center, Selection)
    assert (hit_w_center.word_id, hit_w_center.edge) == ("w2", "start")

    # 窄块 l3 [6000,6080]（8px 宽，无词）：词条带回退命中行右边界 end 而非 start
    narrow_right_x = widget.ms_to_x(6060.0)
    hit_narrow = widget._hit_test(narrow_right_x, y_word)
    assert isinstance(hit_narrow, Selection)
    assert (hit_narrow.line_id, hit_narrow.edge) == ("l3", "end")

    # 实操拖拽行顶文字条接缝右侧 2px：拖动的是 l2.start_ms，l1.end_ms 保持不变
    _drag_horizontal(widget, seam_x + 2.0, seam_x + 2.0 + 50.0, y_line_header)
    lines = widget.project.lyric_tracks[0].lines
    assert lines[0].end_ms == 3000.0
    assert abs(lines[1].start_ms - 3500.0) < 1.0

    # 实操拖拽词条带接缝右侧 2px：拖动的是 w2.start_ms，w1.end_ms 保持不变
    _drag_horizontal(widget, word_seam_x + 2.0, word_seam_x + 2.0 + 40.0, y_word)
    assert lines[0].words[0].end_ms == 2000.0
    assert abs(lines[0].words[1].start_ms - 2400.0) < 1.0


# ---------------------------------------------- vertical scroll & sticky ruler


def test_vertical_scrolling_with_sticky_ruler_and_scrolled_interactions(
    qapp: QApplication,
) -> None:
    project = Project(
        title="Many Tracks",
        audio_tracks=[
            AudioTrack(id=f"a{i}", name=f"Audio {i}", path=f"a{i}.wav", height=110.0)
            for i in range(4)
        ],
        lyric_tracks=[
            LyricTrack(
                id=f"lt{i}",
                name=f"Lyric {i}",
                height=160.0,
                lines=[
                    LyricLine(id=f"ln{i}", start_ms=1000.0, end_ms=3000.0, text=f"L{i}")
                ],
            )
            for i in range(3)
        ],
    )
    widget = TimelineWidget(project, History())
    widget.set_preferences(Preferences())
    widget.resize(1000, 340)
    widget.refresh()

    # 不会把窗口撑爆，且滚动条显示并扣减内容区右边界
    assert widget.minimumHeight() <= 300
    assert not widget._vscroll.isHidden()
    assert widget._content_right() < widget.width()
    assert widget._max_scroll_y() > 300.0

    # 缩小视窗以便验证水平平移与垂直滚动互不干扰
    widget.view_start_ms = 0.0
    widget.view_end_ms = 2000.0
    before_start = widget.view_start_ms
    widget.wheelEvent(_wheel_event(QPointF(HEADER_W + 200.0, 120.0), -120))
    assert widget.scroll_y == 0.0
    assert widget.view_start_ms > before_start

    # Shift + 滚轮、轨道头滚轮、滚动条值变化都能驱动垂直滚动
    widget.wheelEvent(
        _wheel_event(
            QPointF(HEADER_W + 200.0, 120.0),
            -120,
            modifiers=Qt.KeyboardModifier.ShiftModifier,
        )
    )
    after_shift = widget.scroll_y
    assert after_shift > 0.0

    widget.wheelEvent(_wheel_event(QPointF(HEADER_W / 2, 120.0), -120))
    assert widget.scroll_y > after_shift

    widget._vscroll.setValue(200)
    assert widget.scroll_y == 200.0

    # 滚到最底后，顶部标尺边界（含精确 RULER_H）不命中被滚上去的轨道
    widget.view_start_ms = 0.0
    widget.view_end_ms = 10_000.0
    widget.set_scroll_y(widget._max_scroll_y())
    assert widget._track_at(RULER_H / 2) is None
    assert widget._track_at(RULER_H) is None

    # 滚动状态下对底部歌词轨做真实的点击选中与框选
    last_track = widget.tracks[-1]
    screen_y = last_track.y - widget.scroll_y + last_track.height / 2
    assert RULER_H < screen_y < widget.height()
    line_x = widget.ms_to_x(2000.0)
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(line_x, screen_y))
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(line_x, screen_y),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget.selected_line_id == "ln2"

    widget.clear_selection()
    marquee_start = QPointF(widget.ms_to_x(500.0), screen_y - 20.0)
    marquee_end = QPointF(widget.ms_to_x(3500.0), screen_y + 20.0)
    widget.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, marquee_start))
    widget.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, marquee_end))
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            marquee_end,
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget.selected_line_id == "ln2"

    # 渲染冒烟
    assert not widget.grab().isNull()

    # 拉高视窗后 resizeEvent 自动隐藏滚动条并把 scroll_y 归零；set_project 也会归零
    widget.resize(1000, 1200)
    widget.resizeEvent(QResizeEvent(QSize(1000, 1200), QSize(1000, 340)))
    assert widget._vscroll.isHidden()
    assert widget.scroll_y == 0.0
    widget.resize(1000, 340)
    widget.resizeEvent(QResizeEvent(QSize(1000, 340), QSize(1000, 1200)))
    widget.set_scroll_y(150.0)
    assert widget.scroll_y == 150.0
    widget.set_project(Project.empty())
    assert widget.scroll_y == 0.0


# ------------------------------------------- contextMenuEvent & gesture guards


def test_context_menu_event_absorbed_and_gesture_conflicts_guarded(
    qapp: QApplication,
) -> None:
    del qapp
    win = MainWindow(project=_menu_project())
    try:
        tl = win.timeline
        tl.set_preferences(Preferences())
        tl.resize(1168, 600)
        tl.view_start_ms = 0.0
        tl.view_end_ms = 3000.0
        tl.refresh()

        requests: list[ContextMenuRequest] = []
        tl.context_menu_requested.disconnect()
        tl.context_menu_requested.connect(requests.append)

        lyric_view = next(t for t in tl.tracks if t.kind == "lyric")
        lyric_y = lyric_view.y + lyric_view.height / 2

        # 1) QContextMenuEvent 必须被 TimelineWidget 消费，避免冒泡给 MainWindow 弹出 Transport 菜单
        ctx_pos = QPoint(int(tl.ms_to_x(2500.0)), int(lyric_y))
        ctx_event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, ctx_pos, ctx_pos)
        ctx_event.ignore()
        QApplication.sendEvent(tl, ctx_event)
        assert ctx_event.isAccepted()
        assert len(requests) == 1
        requests.clear()

        # 2) 右键拖动不平移视窗（右键专注上下文菜单，平移交给中键拖动和滚轮）
        p0 = QPointF(tl.ms_to_x(2500.0), lyric_y)
        p1 = QPointF(tl.ms_to_x(1500.0), lyric_y)
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                p0,
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.RightButton,
            )
        )
        tl.mouseMoveEvent(
            _mouse_event(
                QEvent.Type.MouseMove,
                p1,
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.RightButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                p1,
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert tl.view_start_ms == 0.0

        # 3) 中键拖动正常平移视窗
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                p0,
                button=Qt.MouseButton.MiddleButton,
                buttons=Qt.MouseButton.MiddleButton,
            )
        )
        tl.mouseMoveEvent(
            _mouse_event(
                QEvent.Type.MouseMove,
                p1,
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.MiddleButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                p1,
                button=Qt.MouseButton.MiddleButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert tl.view_start_ms > 0.0

        # 4) 标尺上与越界坐标触发 QContextMenuEvent：必须消费事件、不弹菜单、不误改活动轨
        active_before = tl.active_track
        for bad_pos in (
            QPoint(int(HEADER_W + 50.0), int(RULER_H / 2)),
            QPoint(-30, int(lyric_y)),
            QPoint(int(tl._content_right()) + 2, int(lyric_y)),
            QPoint(int(HEADER_W + 50.0), tl.height() + 20),
        ):
            bad_ctx = QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, bad_pos, bad_pos
            )
            bad_ctx.ignore()
            QApplication.sendEvent(tl, bad_ctx)
            assert bad_ctx.isAccepted()
        assert requests == []
        assert tl.active_track == active_before

        # 5) 左键拖拽进行中收到 QContextMenuEvent，消费事件且不弹菜单
        tl.view_start_ms = 0.0
        tl.view_end_ms = 10_000.0
        drag_pt = QPointF(tl.ms_to_x(5000.0), lyric_y)
        tl.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, drag_pt))
        during_drag = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, drag_pt.toPoint(), drag_pt.toPoint()
        )
        during_drag.ignore()
        QApplication.sendEvent(tl, during_drag)
        assert during_drag.isAccepted()
        assert requests == []
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                drag_pt,
                buttons=Qt.MouseButton.NoButton,
            )
        )

        # 6) 中键平移进行中收到 QContextMenuEvent，消费事件且不弹菜单
        pan_pt = QPointF(tl.ms_to_x(8000.0), lyric_y)
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                pan_pt,
                button=Qt.MouseButton.MiddleButton,
                buttons=Qt.MouseButton.MiddleButton,
            )
        )
        during_pan = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, pan_pt.toPoint(), pan_pt.toPoint()
        )
        during_pan.ignore()
        QApplication.sendEvent(tl, during_pan)
        assert during_pan.isAccepted()
        assert requests == []
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                pan_pt,
                button=Qt.MouseButton.MiddleButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
    finally:
        win.history.mark_saved()
        win.close()


# --------------------------------------------- context menus for all target types


def test_right_click_context_menus_for_tracks_blocks_words_and_multi_selection(
    qapp: QApplication,
) -> None:
    del qapp
    win = MainWindow(project=_menu_project())
    try:
        tl = win.timeline
        tl.set_preferences(Preferences())
        tl.resize(1168, 600)
        tl.view_start_ms = 0.0
        tl.view_end_ms = 10_000.0
        tl.refresh()

        requests: list[ContextMenuRequest] = []
        tl.context_menu_requested.disconnect()
        tl.context_menu_requested.connect(requests.append)

        lyric_view = next(t for t in tl.tracks if t.kind == "lyric")
        audio_leaf_view = next(t for t in tl.tracks if t.data.id == "a1")
        audio_group_view = next(t for t in tl.tracks if t.data.id == "g1")
        audio_child_view = next(t for t in tl.tracks if t.data.id == "c1")
        lyric_y = lyric_view.y + lyric_view.height / 2

        def _right_click(pos: QPointF) -> ContextMenuRequest:
            before = len(requests)
            pt = pos.toPoint()
            ctx = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pt, pt)
            ctx.ignore()
            QApplication.sendEvent(tl, ctx)
            assert ctx.isAccepted()
            assert len(requests) == before + 1
            return requests[-1]

        # 1) 根音频轨道头：含 Separate、Enabled（可切换并生效）、Solo（非 checkable）
        req_audio = _right_click(
            QPointF(40.0, audio_leaf_view.y + audio_leaf_view.height / 2)
        )
        audio_menu = win.build_timeline_context_menu(req_audio)
        audio_actions = audio_menu.actions()
        assert win.action_separate_audio in audio_actions
        assert win.action_ungroup_audio not in audio_actions
        enabled_act = next(
            a for a in audio_actions if a.text() == tr("action.toggle_track_enabled")
        )
        solo_act = next(
            a for a in audio_actions if a.text() == tr("action.toggle_track_solo")
        )
        assert enabled_act.isCheckable() and enabled_act.isChecked()
        assert not solo_act.isCheckable()
        enabled_act.trigger()
        assert win.project.audio_tracks[0].enabled is False
        audio_menu.deleteLater()

        # 2) 音频分组头：含 Ungroup、不含 Separate
        req_group = _right_click(
            QPointF(40.0, audio_group_view.y + audio_group_view.height / 2)
        )
        group_menu = win.build_timeline_context_menu(req_group)
        assert win.action_ungroup_audio in group_menu.actions()
        assert win.action_separate_audio not in group_menu.actions()
        group_menu.deleteLater()

        # 3) 音频子轨头：不含 Separate / Ungroup / Move
        req_child = _right_click(
            QPointF(40.0, audio_child_view.y + audio_child_view.height / 2)
        )
        child_menu = win.build_timeline_context_menu(req_child)
        child_actions = child_menu.actions()
        assert win.action_separate_audio not in child_actions
        assert win.action_ungroup_audio not in child_actions
        assert win.action_move_track_up not in child_actions
        child_menu.deleteLater()

        # 4) 歌词轨道头：Hidden 动作可切换 lyric.mute
        req_lyric_hdr = _right_click(QPointF(40.0, lyric_y))
        lyric_hdr_menu = win.build_timeline_context_menu(req_lyric_hdr)
        lyric_hdr_actions = lyric_hdr_menu.actions()
        assert win.action_text_draft in lyric_hdr_actions
        assert win.action_align in lyric_hdr_actions
        hidden_act = next(
            a for a in lyric_hdr_actions if a.text() == tr("action.toggle_track_hidden")
        )
        hidden_act.trigger()
        assert win.project.lyric_tracks[0].mute is True
        lyric_hdr_menu.deleteLater()

        # 5) 词块右键 -> 选中词；随后右键行顶文字条边界 -> 清除陈旧 selected_word_id
        bands = tl._lyric_vertical_bands(lyric_view)
        lyric_header_y = (bands.block_top + bands.word_top) / 2
        lyric_word_y = (bands.word_top + bands.word_bottom) / 2
        req_word = _right_click(QPointF(tl.ms_to_x(1500.0), lyric_word_y))
        assert req_word.target_type == "word"
        assert tl.selected_word_id == "w1"
        word_menu = win.build_timeline_context_menu(req_word)
        assert win.action_edit_word in word_menu.actions()
        word_menu.deleteLater()

        # 先切到 w2，再右键词条带重合起点 1000ms -> 应重新选中 w1；右键行顶文字条 -> 命中 l1 并清除词选中
        tl.select_word("l1", "w2")
        req_word_edge = _right_click(QPointF(tl.ms_to_x(1000.0), lyric_word_y))
        assert req_word_edge.target_type == "word"
        assert tl.selected_word_id == "w1"

        req_line_edge = _right_click(QPointF(tl.ms_to_x(1000.0), lyric_header_y))
        assert req_line_edge.target_type == "line"
        assert tl.selected_line_id == "l1"
        assert tl.selected_word_id is None

        # 6) 多选状态下右键含词行 l1（词级 LOD 下）-> 保留多选并弹批量菜单；清空选择动作可用
        tl.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
        req_multi_word_line = _right_click(QPointF(tl.ms_to_x(1500.0), lyric_y))
        assert req_multi_word_line.target_type == "line"
        assert tl.is_multi_selected()
        multi_menu = win.build_timeline_context_menu(req_multi_word_line)
        multi_actions = multi_menu.actions()
        assert win.action_delete_line in multi_actions
        assert win.action_edit_line not in multi_actions
        clear_act = next(
            a for a in multi_actions if a.text() == tr("action.clear_selection")
        )
        clear_act.trigger()
        assert not tl.selected_keys
        multi_menu.deleteLater()

        # 7) 多选状态下右键未选中的 l3 -> 切换为单选 l3 并弹单行菜单
        tl.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
        req_other = _right_click(QPointF(tl.ms_to_x(7000.0), lyric_y))
        assert req_other.target_type == "line"
        assert tl.selected_line_id == "l3"
        assert not tl.is_multi_selected()
        other_menu = win.build_timeline_context_menu(req_other)
        assert win.action_edit_line in other_menu.actions()
        other_menu.deleteLater()

        # 8) 空白区右键 -> 弹空白菜单
        req_empty = _right_click(QPointF(tl.ms_to_x(8500.0), lyric_y))
        assert req_empty.target_type == "empty"
        empty_menu = win.build_timeline_context_menu(req_empty)
        assert win.action_add_line in empty_menu.actions()
        assert win.action_fit in empty_menu.actions()
        empty_menu.deleteLater()
    finally:
        win.history.mark_saved()
        win.close()


# -------------------------------------------- context-aware inspector panel


def test_context_aware_inspector_modes_and_actions(qapp: QApplication) -> None:
    del qapp
    win = MainWindow(project=_menu_project())
    try:
        win.set_ui_language("en")
        tl = win.timeline
        insp = win.inspector
        tl.set_preferences(Preferences())
        tl.resize(1168, 600)
        tl.refresh()

        # 初始无行选中、默认活动轨为歌词轨 -> lyric_track 模式
        assert insp.mode == "lyric_track"
        assert not insp.track_section.isHidden()
        assert insp.block_section.isHidden()
        assert not insp.lyric_track_section.isHidden()
        assert insp.audio_track_section.isHidden()
        assert insp.inspector_line.text() == "Main"
        assert insp.btn_lyric_toggle_hidden.isCheckable()
        assert insp.btn_lyric_solo.isCheckable()

        # 切换歌词轨隐藏/独奏按钮直接同步到模型
        insp.btn_lyric_toggle_hidden.click()
        assert win.project.lyric_tracks[0].mute is True
        insp.btn_lyric_solo.click()
        assert win.project.lyric_tracks[0].solo is True

        # 选中单行（无词）-> line 模式；btn_split_line_words 启用且 tooltip 指向行操作
        tl.select_line("l2")
        assert insp.mode == "line"
        assert not insp.block_section.isHidden()
        assert insp.track_section.isHidden()
        assert not insp.btn_split_line_words.isHidden()
        assert insp.btn_split_line_words.isEnabled()
        assert insp.btn_back_to_line.isHidden()
        assert insp.btn_clear_selection.isHidden()
        assert insp.btn_split.toolTip() == tr("action.split_line")

        # 单行模式下点击 Merge 与下一行合并，点击 Delete 删除单行
        expected_after_merge = 2
        insp.btn_merge.click()
        assert len(win.project.lyric_tracks[0].lines) == expected_after_merge
        win.undo()
        assert len(win.project.lyric_tracks[0].lines) == expected_after_merge + 1
        tl.select_line("l2")
        insp.btn_delete.click()
        assert [line.id for line in win.project.lyric_tracks[0].lines] == ["l1", "l3"]
        win.undo()

        # 选中词 -> word 模式；显示返回选中行按钮，隐藏拆词按钮，tooltip 指向词操作
        tl.select_word("l1", "w1")
        assert insp.mode == "word"
        assert not insp.btn_back_to_line.isHidden()
        assert insp.btn_split_line_words.isHidden()
        assert insp.btn_split.isEnabled()
        assert insp.btn_split.toolTip() == tr("action.split_word")

        # 锁定词本身时，时间与结构按钮均禁用，且父行对齐按钮也禁用
        insp.btn_lock.click()
        assert win.project.lyric_tracks[0].lines[0].words[0].locked is True
        assert not insp.btn_start.isEnabled()
        assert not insp.btn_split.isEnabled()
        assert not insp.btn_align_selected.isEnabled()
        assert tr("ui.locked_tag") in insp.inspector_time.text()
        insp.btn_lock.click()
        assert win.project.lyric_tracks[0].lines[0].words[0].locked is False

        # 父行锁定但词未锁定时，结构类词操作按钮禁用，避免点击后被拒
        win.project.lyric_tracks[0].lines[0].locked = True
        win._update_inspector()
        assert not insp.btn_split.isEnabled()
        assert not insp.btn_merge.isEnabled()
        assert not insp.btn_delete.isEnabled()
        assert not insp.btn_edit.isEnabled()
        assert insp.btn_start.isEnabled()
        win.project.lyric_tracks[0].lines[0].locked = False
        win._update_inspector()

        # 词模式下删除词并撤销
        insp.btn_delete.click()
        assert [w.id for w in win.project.lyric_tracks[0].lines[0].words] == ["w2"]
        win.undo()
        tl.select_word("l1", "w1")

        # 点击返回选中行按钮 -> 回到 line 模式且保留父行选中
        insp.btn_back_to_line.click()
        assert insp.mode == "line"
        assert tl.selected_line_id == "l1"
        assert tl.selected_word_id is None
        # l1 已有词，btn_split_line_words 保持禁用
        assert not insp.btn_split_line_words.isEnabled()

        # 多选行 -> multi 模式；全锁定时禁用删除，解锁后支持批量删除与清空选择
        tl.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
        assert insp.mode == "multi"
        assert not insp.btn_clear_selection.isHidden()
        assert insp.btn_delete.isEnabled()
        assert not insp.btn_split.isEnabled()
        insp.btn_lock.click()
        assert not insp.btn_delete.isEnabled()
        insp.btn_lock.click()
        assert insp.btn_delete.isEnabled()
        insp.btn_delete.click()
        assert [line.id for line in win.project.lyric_tracks[0].lines] == ["l3"]
        win.undo()
        tl.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
        insp.btn_clear_selection.click()
        assert not tl.selected_keys
        assert insp.mode == "lyric_track"

        # 歌词轨检查器支持新增/排序/删除歌词轨，且歌手名会出现在副标题
        win.project.lyric_tracks[0].singer = "Alice"
        win._update_inspector()
        assert insp.inspector_time.text() == (f"Alice · {tr('ui.line_count', count=3)}")
        insp.btn_add_lyric_track.click()
        expected_lyric_tracks = 2
        assert len(win.project.lyric_tracks) == expected_lyric_tracks
        insp.btn_move_track_up.click()
        assert win.project.lyric_tracks[0].id != "t1"
        insp.btn_remove_track.click()
        assert len(win.project.lyric_tracks) == 1

        # 切换活动轨为根音频轨 / 音频分组 / 音频子轨
        tl.select_track("audio", 0)
        assert insp.mode == "audio_track"
        assert not insp.btn_separate_audio.isHidden()
        assert insp.btn_ungroup_audio.isHidden()
        assert not insp.track_move_row_widget.isHidden()
        assert insp.btn_audio_toggle_enabled.isChecked()
        assert not insp.btn_audio_solo.isCheckable()
        insp.btn_audio_toggle_enabled.click()
        assert win.project.audio_tracks[0].enabled is False
        assert not insp.btn_audio_toggle_enabled.isChecked()
        insp.btn_audio_solo.click()
        assert win.project.audio_tracks[0].enabled is True

        tl.select_track("audio", 1)  # g1 group
        assert insp.mode == "audio_track"
        assert insp.btn_separate_audio.isHidden()
        assert not insp.btn_ungroup_audio.isHidden()
        assert insp.inspector_time.text() == tr("ui.audio_group", count=1)

        tl.select_track("audio", 2)  # c1 child stem
        assert insp.mode == "audio_track"
        assert insp.btn_separate_audio.isHidden()
        assert insp.btn_ungroup_audio.isHidden()
        assert insp.track_move_row_widget.isHidden()

        # 未知 stem_type 回退到原字符串，不泄露原始 key
        custom_stem = AudioTrack(
            id="c_custom", name="Piano", stem_type="piano", parent_id="g1"
        )
        insp.update_selection(None, None, active_track=custom_stem)
        assert insp.inspector_time.text() == f"piano · {tr('ui.audio')}"

        # 切换语言立即重译上下文标签与按钮
        win.set_ui_language("zh")
        assert insp.inspector_context.text() == tr("inspector.context_audio_track")
        assert insp.btn_track_properties.text() == tr("action.track_properties")

        # 独立 InspectorPanel：构造即满足 empty 不变量，且单独 retranslate_ui 同步重译
        standalone = InspectorPanel(10.0)
        assert standalone.mode == "empty"
        assert standalone.track_section.isHidden()
        assert standalone.line_extra_section.isHidden()
        assert not standalone.btn_split.isEnabled()
        assert standalone.inspector_line.text() == tr("ui.no_line_selected")
        set_language("en")
        standalone.retranslate_ui()
        assert standalone.inspector_line.text() == tr("ui.no_line_selected")
        standalone.update_selection(None, None, active_track=custom_stem)
        set_language("zh")
        standalone.retranslate_ui()
        assert standalone.inspector_context.text() == tr(
            "inspector.context_audio_track"
        )
    finally:
        win.set_ui_language("en")
        win.history.mark_saved()
        win.close()


def test_stale_line_cache_after_undo_keeps_inspector_word_and_parent_line_working(
    qapp: QApplication,
) -> None:
    del qapp
    project = Project.empty("stale-cache")
    track = LyricTrack(
        id="t1",
        name="Main",
        lines=[
            LyricLine(
                id="l1",
                text="hello world",
                start_ms=1000.0,
                end_ms=3000.0,
                words=[
                    Word(id="w1", text="hello", start_ms=1000.0, end_ms=2000.0),
                    Word(id="w2", text="world", start_ms=2000.0, end_ms=3000.0),
                ],
            )
        ],
    )
    project.lyric_tracks = [track]
    win = MainWindow(project=project)
    try:
        tl = win.timeline
        insp = win.inspector
        new_line = LyricLine(id="l2", text="second", start_ms=4000.0, end_ms=6000.0)
        cmd = ReplaceLinesCommand(
            "t1", list(track.lines), [*track.lines, new_line], "command.add_line"
        )
        assert win.history.execute(cmd, win.project)
        tl.refresh()
        win._project_edited()

        # 多选且主选为即将被 undo 删掉的 l2
        tl.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l2")
        assert tl.selected_line_id == "l2"

        # undo 删掉 l2 后，timeline.refresh() 把主选提升为 l1
        win.undo()
        assert tl.selected_line_id == "l1"
        assert insp.mode == "line"
        assert insp.word_list.count() > 0

        # 点击检查器词列表里的 w1 不应因陈旧 _current_line_id 清空选择
        item = insp.word_list.item(0)
        assert item is not None
        insp._on_item_clicked(item)
        assert tl.selected_line_id == "l1"
        assert tl.selected_word_id == "w1"
        assert insp.mode == "word"

        # 点击返回选中行也正常切回 l1
        insp.btn_back_to_line.click()
        assert tl.selected_line_id == "l1"
        assert tl.selected_word_id is None
        assert insp.mode == "line"
    finally:
        win.history.mark_saved()
        win.close()


def test_clicking_track_header_switches_inspector_without_breaking_toggle_buttons(
    qapp: QApplication,
) -> None:
    del qapp
    win = MainWindow(project=_menu_project())
    try:
        tl = win.timeline
        insp = win.inspector
        tl.set_preferences(Preferences())
        tl.resize(1168, 600)
        tl.refresh()

        audio_leaf_view = next(t for t in tl.tracks if t.data.id == "a1")
        tl.select_line("l1")
        assert insp.mode == "line"

        # 点击音频轨道头主体 -> 清除行选择并切到该音频轨的检查器视图
        header_pt = QPointF(40.0, audio_leaf_view.y + audio_leaf_view.height / 2)
        tl.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, header_pt))
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                header_pt,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert tl.selected_line_id is None
        assert tl.active_track == ("audio", 0)
        assert insp.mode == "audio_track"
        assert insp.inspector_line.text() == "Mix"

        # 再次选中行后，点击轨道头的 E 按钮只切换静音，不清空当前行选择
        tl.select_line("l1")
        assert insp.mode == "line"
        enabled_rect = tl._track_button_rects(audio_leaf_view)["enabled"]
        btn_center = enabled_rect.center()
        tl.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, btn_center))
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                btn_center,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert win.project.audio_tracks[0].enabled is False
        assert tl.selected_line_id == "l1"
        assert insp.mode == "line"
    finally:
        win.history.mark_saved()
        win.close()


# ------------------------- vertical hit bands, overlap, min height & hover


def test_vertical_hit_bands_for_coincident_and_overlapping_boundaries(
    qapp: QApplication,
) -> None:
    del qapp
    # 场景 A：相邻两行且词边界与行边界完全重合（L1 尾词 w2 与 L2 首词 w3 均压在 3000ms）
    # 场景 B：相交两行（L3 [5000,8000] 含 w5 [5500,7000] 与 L4 [7000,9500] 含 w6 [7500,8500]）
    #         使 w5.end (7000) 紧贴 L4.start (7000)，且 L3.end (8000) 穿过 w6 [7500,8500]
    project = Project(
        title="zones",
        lyric_tracks=[
            LyricTrack(
                id="t1",
                name="Main",
                lines=[
                    LyricLine(
                        id="l1",
                        start_ms=1000.0,
                        end_ms=3000.0,
                        text="ab",
                        words=[
                            Word(id="w1", start_ms=1000.0, end_ms=2000.0, text="a"),
                            Word(id="w2", start_ms=2000.0, end_ms=3000.0, text="b"),
                        ],
                    ),
                    LyricLine(
                        id="l2",
                        start_ms=3000.0,
                        end_ms=4500.0,
                        text="cd",
                        words=[
                            Word(id="w3", start_ms=3000.0, end_ms=3800.0, text="c"),
                            Word(id="w4", start_ms=3800.0, end_ms=4200.0, text="d"),
                        ],
                    ),
                    LyricLine(
                        id="l3",
                        start_ms=5000.0,
                        end_ms=8000.0,
                        text="ef",
                        words=[
                            Word(id="w5", start_ms=5500.0, end_ms=7000.0, text="e"),
                        ],
                    ),
                    LyricLine(
                        id="l4",
                        start_ms=7000.0,
                        end_ms=9500.0,
                        text="gh",
                        words=[
                            Word(id="w6", start_ms=7500.0, end_ms=8500.0, text="g"),
                            Word(id="w7", start_ms=8200.0, end_ms=9000.0, text="h"),
                        ],
                    ),
                ],
            )
        ],
    )
    widget = TimelineWidget(project, History())
    widget.set_preferences(Preferences())
    widget.resize(1168, 400)  # 内容区 1000px -> 10 ms/px（词级 LOD）
    widget.view_start_ms = 0.0
    widget.view_end_ms = 10_000.0
    widget.refresh()
    track_view = widget.tracks[0]
    bands = widget._lyric_vertical_bands(track_view)
    y_line_header = (bands.block_top + bands.word_top) / 2
    y_word_band = (bands.word_top + bands.word_bottom) / 2
    y_line_footer = (bands.word_bottom + bands.block_bottom) / 2

    # 1) 重合接缝 3000ms：词条带抓词边界，行顶文字条与行底留白抓行边界
    seam = widget.ms_to_x(3000.0)
    hit_word_left = widget._hit_test(seam - 2.0, y_word_band)
    hit_word_right = widget._hit_test(seam + 2.0, y_word_band)
    assert isinstance(hit_word_left, Selection)
    assert (hit_word_left.line_id, hit_word_left.word_id, hit_word_left.edge) == (
        "l1",
        "w2",
        "end",
    )
    assert isinstance(hit_word_right, Selection)
    assert (hit_word_right.line_id, hit_word_right.word_id, hit_word_right.edge) == (
        "l2",
        "w3",
        "start",
    )

    # 压正中接缝像素且仅选中父行（未选词）时，parent_unselected 优先该父行的词边界
    widget.select_line("l2")
    hit_seam_parent_l2 = widget._hit_test(seam, y_word_band)
    assert isinstance(hit_seam_parent_l2, Selection)
    assert (
        hit_seam_parent_l2.line_id,
        hit_seam_parent_l2.word_id,
        hit_seam_parent_l2.edge,
    ) == ("l2", "w3", "start")
    widget.select_line("l1")
    hit_seam_parent_l1 = widget._hit_test(seam, y_word_band)
    assert isinstance(hit_seam_parent_l1, Selection)
    assert (
        hit_seam_parent_l1.line_id,
        hit_seam_parent_l1.word_id,
        hit_seam_parent_l1.edge,
    ) == ("l1", "w2", "end")
    widget.clear_selection()

    for y_line_band in (y_line_header, y_line_footer):
        hit_l_left = widget._hit_test(seam - 2.0, y_line_band)
        hit_l_right = widget._hit_test(seam + 2.0, y_line_band)
        assert isinstance(hit_l_left, Selection)
        assert (hit_l_left.line_id, hit_l_left.word_id, hit_l_left.edge) == (
            "l1",
            None,
            "end",
        )
        assert isinstance(hit_l_right, Selection)
        assert (hit_l_right.line_id, hit_l_right.word_id, hit_l_right.edge) == (
            "l2",
            None,
            "start",
        )

    # 2) 词条带实际拖动 w2.end 向内收缩 200ms，不改变 l1.end_ms 与 l2.start_ms
    _drag_horizontal(widget, seam - 2.0, seam - 22.0, y_word_band)
    expected_w2_end = 2800.0
    expected_l1_end = 3000.0
    assert abs(project.lyric_tracks[0].lines[0].words[1].end_ms - expected_w2_end) < 1.0
    assert project.lyric_tracks[0].lines[0].end_ms == expected_l1_end
    assert project.lyric_tracks[0].lines[1].start_ms == expected_l1_end

    # 3) 词条带拖动 w3.start 向外拉过 l2.start_ms：确认确实选中了 w3 并进入拖拽，且仍夹紧在 3000ms
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(seam + 2.0, y_word_band))
    )
    assert widget.selected_word_id == "w3"
    assert widget._drag is not None and widget._drag.word_id == "w3"
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(seam - 40.0, y_word_band),
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(seam - 40.0, y_word_band),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert project.lyric_tracks[0].lines[1].words[0].start_ms == expected_l1_end
    assert project.lyric_tracks[0].lines[1].start_ms == expected_l1_end

    # 4) 相交句子：w5.end (7000) 贴着 L4.start (7000) -> 词条带抓 w5.end，行顶文字条抓 L4.start
    overlap_x = widget.ms_to_x(7000.0)
    hit_overlap_word = widget._hit_test(overlap_x, y_word_band)
    assert isinstance(hit_overlap_word, Selection)
    assert (
        hit_overlap_word.line_id,
        hit_overlap_word.word_id,
        hit_overlap_word.edge,
    ) == ("l3", "w5", "end")
    hit_overlap_line = widget._hit_test(overlap_x, y_line_header)
    assert isinstance(hit_overlap_line, Selection)
    assert (
        hit_overlap_line.line_id,
        hit_overlap_line.word_id,
        hit_overlap_line.edge,
    ) == ("l4", None, "start")

    # 5) 相交句子：L3.end (8000) 穿过 w6 [7500,8500] -> 词条带命中 w6 本体，行顶文字条命中 L3.end
    cross_x = widget.ms_to_x(8000.0)
    hit_cross_word = widget._hit_test(cross_x, y_word_band)
    assert isinstance(hit_cross_word, Selection)
    assert (hit_cross_word.line_id, hit_cross_word.word_id, hit_cross_word.edge) == (
        "l4",
        "w6",
        "body",
    )
    hit_cross_line = widget._hit_test(cross_x, y_line_header)
    assert isinstance(hit_cross_line, Selection)
    assert (
        hit_cross_line.line_id,
        hit_cross_line.word_id,
        hit_cross_line.edge,
    ) == ("l3", None, "end")

    # 6) 同行内重叠词 w6 [7500,8500] 与 w7 [8200,9000]：未选中时命中后绘制置顶的 w7
    widget.clear_selection()
    hit_intra_overlap = widget._hit_test(widget.ms_to_x(8350.0), y_word_band)
    assert isinstance(hit_intra_overlap, Selection)
    assert (hit_intra_overlap.word_id, hit_intra_overlap.edge) == ("w7", "body")

    # 7) 词条带回退：L2.end (4500) 与最后一个词 w4.end (4200) 有空隙，在词条带仍可抓到 L2.end
    hit_fallback = widget._hit_test(widget.ms_to_x(4500.0), y_word_band)
    assert isinstance(hit_fallback, Selection)
    assert (hit_fallback.line_id, hit_fallback.word_id, hit_fallback.edge) == (
        "l2",
        None,
        "end",
    )

    # 8) 行级 LOD（放大视野使 ms_per_px > word_lod_ms_per_px）：词条带纵坐标也直接命中行
    widget.view_start_ms = 0.0
    widget.view_end_ms = 80_000.0  # 80 ms/px > 默认 40 ms/px
    assert not widget._words_visible()
    hit_line_lod = widget._hit_test(widget.ms_to_x(3000.0) + 2.0, y_word_band)
    assert isinstance(hit_line_lod, Selection)
    assert (hit_line_lod.line_id, hit_line_lod.word_id, hit_line_lod.edge) == (
        "l2",
        None,
        "start",
    )

    # 9) 滚出左侧轨道头背后的不可见边界（end_x < HEADER_W）不会被盲抓
    widget.view_start_ms = 3020.0
    widget.view_end_ms = 13_020.0  # l1.end (3000) 落在 HEADER_W - 2px
    hit_offscreen = widget._hit_test(HEADER_W + 2.0, y_line_header)
    assert not (
        isinstance(hit_offscreen, Selection)
        and hit_offscreen.line_id == "l1"
        and hit_offscreen.edge == "end"
    )


def test_min_track_height_clamps_word_band_and_hover_edge_highlight(
    qapp: QApplication,
) -> None:
    del qapp
    project = Project(
        title="min-height",
        lyric_tracks=[
            LyricTrack(
                id="t1",
                name="Top",
                height=TRACK_MIN_H,
                lines=[
                    LyricLine(
                        id="l1",
                        start_ms=1000.0,
                        end_ms=3000.0,
                        text="hello",
                        words=[
                            Word(id="w1", start_ms=1000.0, end_ms=2000.0, text="hel"),
                            Word(id="w2", start_ms=2000.0, end_ms=3000.0, text="lo"),
                        ],
                    ),
                    LyricLine(
                        id="l2",
                        start_ms=3500.0,
                        end_ms=4500.0,
                        text="mid",
                    ),
                    LyricLine(
                        id="l3",
                        start_ms=4800.0,
                        end_ms=5600.0,
                        text="end",
                    ),
                ],
            ),
            LyricTrack(
                id="t2",
                name="Bottom",
                height=200.0,
                lines=[
                    LyricLine(
                        id="b1",
                        start_ms=1000.0,
                        end_ms=3000.0,
                        text="low",
                        words=[
                            Word(id="bw1", start_ms=1000.0, end_ms=2000.0, text="lo"),
                        ],
                    )
                ],
            ),
        ],
    )
    widget = TimelineWidget(project, History())
    widget.set_preferences(Preferences())
    widget.resize(1168, 240)  # 触发垂直滚动条（>= minimumHeight=240）
    widget.view_start_ms = 0.0
    widget.view_end_ms = 6000.0
    widget.refresh()
    # 先触发一次初始布局/滚动条同步，再读取像素坐标
    assert not widget.grab().isNull()
    track_view = widget.tracks[0]
    assert track_view.height == TRACK_MIN_H

    # 1) 压到最小高度 80px 时，词条严格落在行块底框之内，不越界
    bands = widget._lyric_vertical_bands(track_view)
    assert (
        bands.block_top
        < bands.word_top
        < bands.word_bottom
        <= bands.block_bottom - WORD_BOTTOM_PAD_Y
    )

    # 2) 像素级验收：悬停词边界仅在词条高度画 ACCENT，行顶文字条无高亮；悬停行边界则在行顶也画 ACCENT
    x_edge = widget.ms_to_x(1000.0)
    y_word_band = (bands.word_top + bands.word_bottom) / 2
    y_line_header = (bands.block_top + bands.word_top) / 2
    accent_rgb = QColor(ACCENT).rgb()
    locked_rgb = QColor(LOCKED).rgb()
    sample_x = round(x_edge + 1.0)

    _hover(widget, x_edge, y_word_band)
    assert widget._hover_edge == Selection("word", 0, "l1", "w1", "start")
    assert widget.cursor().shape() == Qt.CursorShape.SizeHorCursor
    img_word = widget.grab().toImage()
    assert img_word.pixel(sample_x, round(y_word_band)) == accent_rgb
    assert img_word.pixel(sample_x, round(y_line_header)) != accent_rgb

    # 锁定词时改画 LOCKED 色
    project.lyric_tracks[0].lines[0].words[0].locked = True
    img_locked = widget.grab().toImage()
    assert img_locked.pixel(sample_x, round(y_word_band)) == locked_rgb
    project.lyric_tracks[0].lines[0].words[0].locked = False

    _hover(widget, x_edge, y_line_header)
    assert widget._hover_edge == Selection("line", 0, "l1", None, "start")
    img_line = widget.grab().toImage()
    assert img_line.pixel(sample_x, round(y_line_header)) == accent_rgb

    # 3) 多选状态：已选行 l1 屏蔽悬停边界高亮；未选行 l3 仍显示高亮且与点击语义一致
    widget.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
    # 选中多行时若此前正悬停在被屏蔽的 l1 边界上，应立刻清除高亮并复原光标
    assert widget._hover_edge is None
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor
    _hover(widget, x_edge, y_word_band)
    assert widget._hover_edge is None
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor

    x_l3 = widget.ms_to_x(4800.0)
    _hover(widget, x_l3, y_line_header)
    assert widget._hover_edge == Selection("line", 0, "l3", None, "start")
    assert widget.cursor().shape() == Qt.CursorShape.SizeHorCursor

    # 4) 滚轮、失焦、滚动条变化与 leaveEvent 均清除高亮并复原光标
    widget.wheelEvent(_wheel_event(QPointF(x_l3, y_line_header), -120))
    assert widget._hover_edge is None
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor

    widget.clear_selection()
    widget.view_start_ms = 0.0
    widget.view_end_ms = 6000.0
    _hover(widget, x_edge, y_word_band)
    assert widget._hover_edge is not None
    widget.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    assert widget._hover_edge is None
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor

    _hover(widget, x_edge, y_word_band)
    assert widget._hover_edge is not None
    widget.leaveEvent(QEvent(QEvent.Type.Leave))
    assert widget._hover_edge is None
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor

    # 5) 垂直滚动后（scroll_y > 0），底部轨道仍按屏幕 y + scroll_y 准确区分词条带与行顶文字条
    widget.set_scroll_y(60.0)
    assert widget.scroll_y > 0.0
    bottom_view = widget.tracks[1]
    bottom_bands = widget._lyric_vertical_bands(bottom_view)
    y_bottom_word_screen = (
        bottom_bands.word_top + bottom_bands.word_bottom
    ) / 2 - widget.scroll_y
    y_bottom_header_screen = (
        bottom_bands.block_top + bottom_bands.word_top
    ) / 2 - widget.scroll_y
    assert RULER_H < y_bottom_header_screen < y_bottom_word_screen < widget.height()
    hit_scrolled_word = widget._hit_test(x_edge, y_bottom_word_screen)
    assert isinstance(hit_scrolled_word, Selection)
    assert (hit_scrolled_word.line_id, hit_scrolled_word.word_id) == ("b1", "bw1")
    hit_scrolled_line = widget._hit_test(x_edge, y_bottom_header_screen)
    assert isinstance(hit_scrolled_line, Selection)
    assert (hit_scrolled_line.line_id, hit_scrolled_line.word_id) == ("b1", None)


def test_middle_button_2d_plane_panning(qapp: QApplication) -> None:
    del qapp
    project = _menu_project()
    widget = TimelineWidget(project, History())
    widget.set_preferences(Preferences())
    widget.resize(1168, 320)
    widget.view_start_ms = 1000.0
    widget.view_end_ms = 5000.0
    widget.refresh()
    assert not widget.grab().isNull()

    max_scroll = widget._max_scroll_y()
    assert max_scroll > 100.0
    ms_per_px = widget._ms_per_px()

    # 1) 对角中键拖动：向左 100px、向上 80px -> 时间轴向右看更晚、轨道向下滚动 80px
    p0 = QPointF(HEADER_W + 400.0, 200.0)
    p1 = QPointF(p0.x() - 100.0, p0.y() - 80.0)
    widget.mousePressEvent(_middle_event(QEvent.Type.MouseButtonPress, p0))
    assert widget.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    widget.mouseMoveEvent(_middle_event(QEvent.Type.MouseMove, p1))
    expected_start = 1000.0 + 100.0 * ms_per_px
    assert abs(widget.view_start_ms - expected_start) < 1.0
    assert abs(widget.view_end_ms - (expected_start + 4000.0)) < 1.0
    assert widget.scroll_y == 80.0
    assert widget._vscroll.value() == round(80.0)
    assert widget.cursor().shape() == Qt.CursorShape.ClosedHandCursor

    # 中键拖动期间误触滚轮会被吞掉，不破坏视窗也不弹回
    wheel_during_pan = _wheel_event(
        p1, 120, modifiers=Qt.KeyboardModifier.ControlModifier
    )
    wheel_during_pan.ignore()
    widget.wheelEvent(wheel_during_pan)
    assert wheel_during_pan.isAccepted()
    assert abs(widget.view_start_ms - expected_start) < 1.0
    assert widget.scroll_y == 80.0

    # 2) 继续大幅向左上方拖：分别夹紧到右编辑余量末尾与 max_scroll_y
    p_far = QPointF(p0.x() - 20_000.0, p0.y() - 20_000.0)
    widget.mouseMoveEvent(_middle_event(QEvent.Type.MouseMove, p_far))
    assert widget.scroll_y == max_scroll
    assert abs(widget.view_end_ms - widget._view_duration()) < 1.0
    assert widget.view_end_ms > project.duration_ms()

    # 3) 往右下拖过起点：夹紧到 0.0 / 0.0，松开后复原光标且后续移动不再平移
    p_origin = QPointF(p0.x() + 20_000.0, p0.y() + 20_000.0)
    widget.mouseMoveEvent(_middle_event(QEvent.Type.MouseMove, p_origin))
    assert widget.view_start_ms == 0.0
    assert widget.scroll_y == 0.0
    widget.mouseReleaseEvent(_middle_event(QEvent.Type.MouseButtonRelease, p_origin))
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor
    _hover(widget, p1.x(), p1.y())
    assert widget.view_start_ms == 0.0
    assert widget.scroll_y == 0.0

    # 4) 从非零 scroll_y 起拖（80 -> 向下拖 30px -> 50）
    widget.set_scroll_y(80.0)
    widget.mousePressEvent(_middle_event(QEvent.Type.MouseButtonPress, p0))
    p_down = QPointF(p0.x(), p0.y() + 30.0)
    widget.mouseMoveEvent(_middle_event(QEvent.Type.MouseMove, p_down))
    assert widget.scroll_y == 50.0
    widget.mouseReleaseEvent(_middle_event(QEvent.Type.MouseButtonRelease, p_down))

    # 5) 拖动中途 focusOutEvent 与 set_project() 均取消平移并复原光标
    widget.mousePressEvent(_middle_event(QEvent.Type.MouseButtonPress, p0))
    assert widget.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    widget.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor
    widget.mouseMoveEvent(_middle_event(QEvent.Type.MouseMove, p1))
    assert widget.scroll_y == 50.0

    widget.mousePressEvent(_middle_event(QEvent.Type.MouseButtonPress, p0))
    assert widget.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    widget.set_project(_menu_project())
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor
    widget.mouseMoveEvent(_middle_event(QEvent.Type.MouseMove, p1))
    assert widget.view_start_ms == 0.0
    assert widget.scroll_y == 0.0

    # 6) 视窗宽度超出 _view_duration() 时夹紧到 [0, _view_duration()]；无纵向溢出时 scroll_y 恒为 0
    widget.resize(1168, 1200)
    widget.resizeEvent(QResizeEvent(QSize(1168, 1200), QSize(1168, 320)))
    assert widget._max_scroll_y() == 0.0
    widget.view_start_ms = 0.0
    widget.view_end_ms = widget._view_duration() + 5000.0
    widget.mousePressEvent(_middle_event(QEvent.Type.MouseButtonPress, p0))
    widget.mouseMoveEvent(
        _middle_event(QEvent.Type.MouseMove, QPointF(p0.x() - 100.0, p0.y() - 150.0))
    )
    widget.mouseReleaseEvent(
        _middle_event(
            QEvent.Type.MouseButtonRelease, QPointF(p0.x() - 100.0, p0.y() - 150.0)
        )
    )
    assert widget.view_start_ms == 0.0
    assert widget.view_end_ms == widget._view_duration()
    assert widget.scroll_y == 0.0

    # 无纵向溢出、窄视窗时水平平移仍正常生效
    widget.view_start_ms = 0.0
    widget.view_end_ms = 4000.0
    widget.mousePressEvent(_middle_event(QEvent.Type.MouseButtonPress, p0))
    widget.mouseMoveEvent(
        _middle_event(QEvent.Type.MouseMove, QPointF(p0.x() - 100.0, p0.y() - 150.0))
    )
    widget.mouseReleaseEvent(
        _middle_event(
            QEvent.Type.MouseButtonRelease, QPointF(p0.x() - 100.0, p0.y() - 150.0)
        )
    )
    assert widget.scroll_y == 0.0
    assert widget.view_start_ms > 0.0


def test_auto_page_ignores_sub_millisecond_left_edge_jitter(qapp: QApplication) -> None:
    del qapp
    project = _adjacent_project()
    widget = TimelineWidget(project, History())
    widget.set_preferences(Preferences())
    widget.resize(1168, 400)
    widget.view_start_ms = 2000.0
    widget.view_end_ms = 4000.0

    # 采样帧取整导致略小于 view_start_ms（< 1ms）时不应误触发翻页
    widget.set_playhead(1999.5, ensure_visible=True)
    assert widget.view_start_ms == 2000.0
    assert widget.view_end_ms == 4000.0

    # 真正落在视窗左侧外部时仍正常翻页
    widget.set_playhead(1500.0, ensure_visible=True)
    assert widget.view_start_ms < 2000.0
