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
from PySide6.QtGui import QContextMenuEvent, QMouseEvent, QResizeEvent, QWheelEvent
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
    block_top, word_top, word_bottom, block_bottom = widget._lyric_vertical_bands(
        track_view
    )
    y_line_header = (block_top + word_top) / 2
    y_word = (word_top + word_bottom) / 2
    assert word_bottom < block_bottom

    seam_x = widget.ms_to_x(3000.0)
    # 顶部黄区（行文字条）：接缝左侧 2px -> 左侧行 l1 的右边界；右侧 2px -> 右侧行 l2 的左边界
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

    # 恰好压在正中接缝像素（黄区）：优先已选中行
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

    # 相邻词 w1 [1000,2000] 与 w2 [2000,3000] 接缝在词条红区同理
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

    # 窄块 l3 [6000,6080]（8px 宽，无词）：红区回退命中行右边界 end 而非 start
    narrow_right_x = widget.ms_to_x(6060.0)
    hit_narrow = widget._hit_test(narrow_right_x, y_word)
    assert isinstance(hit_narrow, Selection)
    assert (hit_narrow.line_id, hit_narrow.edge) == ("l3", "end")

    # 实操拖拽黄区行接缝右侧 2px：拖动的是 l2.start_ms，l1.end_ms 保持不变
    press_line = QPointF(seam_x + 2.0, y_line_header)
    release_line = QPointF(seam_x + 2.0 + 50.0, y_line_header)  # +500ms
    widget.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, press_line))
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            release_line,
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            release_line,
            buttons=Qt.MouseButton.NoButton,
        )
    )
    lines = widget.project.lyric_tracks[0].lines
    assert lines[0].end_ms == 3000.0
    assert abs(lines[1].start_ms - 3500.0) < 1.0

    # 实操拖拽词接缝右侧 2px：拖动的是 w2.start_ms，w1.end_ms 保持不变
    press_word = QPointF(word_seam_x + 2.0, y_word)
    release_word = QPointF(word_seam_x + 2.0 + 40.0, y_word)  # +400ms
    widget.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, press_word))
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            release_word,
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            release_word,
            buttons=Qt.MouseButton.NoButton,
        )
    )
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

        # 5) 词块右键 -> 选中词；随后右键同一行的黄区行边界 -> 清除陈旧 selected_word_id
        block_top, word_top, _word_bottom, _block_bottom = tl._lyric_vertical_bands(
            lyric_view
        )
        lyric_header_y = (block_top + word_top) / 2
        req_word = _right_click(QPointF(tl.ms_to_x(1500.0), lyric_y))
        assert req_word.target_type == "word"
        assert tl.selected_word_id == "w1"
        word_menu = win.build_timeline_context_menu(req_word)
        assert win.action_edit_word in word_menu.actions()
        word_menu.deleteLater()

        # 词条红区压在重合起点 1000ms 上仍命中词 w1；移到顶部黄区则命中行 l1 并清除词选中
        req_word_edge = _right_click(QPointF(tl.ms_to_x(1000.0), lyric_y))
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


# --------------------------- red/yellow vertical zones, overlap & min height


def test_red_yellow_zones_for_coincident_and_overlapping_boundaries(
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
    block_top, word_top, word_bottom, block_bottom = widget._lyric_vertical_bands(
        track_view
    )
    y_top_yellow = (block_top + word_top) / 2
    y_red = (word_top + word_bottom) / 2
    y_bottom_yellow = (word_bottom + block_bottom) / 2

    # 1) 重合接缝 3000ms：红区抓词边界，上下黄区抓行边界
    seam = widget.ms_to_x(3000.0)
    hit_red_left = widget._hit_test(seam - 2.0, y_red)
    hit_red_right = widget._hit_test(seam + 2.0, y_red)
    assert isinstance(hit_red_left, Selection)
    assert (hit_red_left.line_id, hit_red_left.word_id, hit_red_left.edge) == (
        "l1",
        "w2",
        "end",
    )
    assert isinstance(hit_red_right, Selection)
    assert (hit_red_right.line_id, hit_red_right.word_id, hit_red_right.edge) == (
        "l2",
        "w3",
        "start",
    )

    for y_yellow in (y_top_yellow, y_bottom_yellow):
        hit_y_left = widget._hit_test(seam - 2.0, y_yellow)
        hit_y_right = widget._hit_test(seam + 2.0, y_yellow)
        assert isinstance(hit_y_left, Selection)
        assert (hit_y_left.line_id, hit_y_left.word_id, hit_y_left.edge) == (
            "l1",
            None,
            "end",
        )
        assert isinstance(hit_y_right, Selection)
        assert (hit_y_right.line_id, hit_y_right.word_id, hit_y_right.edge) == (
            "l2",
            None,
            "start",
        )

    # 2) 红区实际拖动 w2.end 向内收缩 200ms，不改变 l1.end_ms 与 l2.start_ms
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(seam - 2.0, y_red))
    )
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(seam - 22.0, y_red),
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(seam - 22.0, y_red),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    expected_w2_end = 2800.0
    expected_l1_end = 3000.0
    assert abs(project.lyric_tracks[0].lines[0].words[1].end_ms - expected_w2_end) < 1.0
    assert project.lyric_tracks[0].lines[0].end_ms == expected_l1_end
    assert project.lyric_tracks[0].lines[1].start_ms == expected_l1_end

    # 3) 红区拖动 w3.start 向外拉过 l2.start_ms（不联动扩行，仍夹紧在 3000ms）
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(seam + 2.0, y_red))
    )
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(seam - 40.0, y_red),
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(seam - 40.0, y_red),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert project.lyric_tracks[0].lines[1].words[0].start_ms == expected_l1_end
    assert project.lyric_tracks[0].lines[1].start_ms == expected_l1_end

    # 4) 相交句子：w5.end (7000) 贴着 L4.start (7000) -> 红区抓 w5.end，黄区抓 L4.start
    overlap_x = widget.ms_to_x(7000.0)
    hit_overlap_red = widget._hit_test(overlap_x, y_red)
    assert isinstance(hit_overlap_red, Selection)
    assert (
        hit_overlap_red.line_id,
        hit_overlap_red.word_id,
        hit_overlap_red.edge,
    ) == ("l3", "w5", "end")
    hit_overlap_yellow = widget._hit_test(overlap_x, y_top_yellow)
    assert isinstance(hit_overlap_yellow, Selection)
    assert (
        hit_overlap_yellow.line_id,
        hit_overlap_yellow.word_id,
        hit_overlap_yellow.edge,
    ) == ("l4", None, "start")

    # 5) 相交句子：L3.end (8000) 穿过 w6 [7500,8500] -> 红区命中 w6 本体，黄区命中 L3.end
    cross_x = widget.ms_to_x(8000.0)
    hit_cross_red = widget._hit_test(cross_x, y_red)
    assert isinstance(hit_cross_red, Selection)
    assert (hit_cross_red.line_id, hit_cross_red.word_id, hit_cross_red.edge) == (
        "l4",
        "w6",
        "body",
    )
    hit_cross_yellow = widget._hit_test(cross_x, y_top_yellow)
    assert isinstance(hit_cross_yellow, Selection)
    assert (
        hit_cross_yellow.line_id,
        hit_cross_yellow.word_id,
        hit_cross_yellow.edge,
    ) == ("l3", None, "end")

    # 6) 红区回退：L2.end (4500) 与最后一个词 w4.end (4200) 有空隙，在红区仍可抓到 L2.end
    hit_fallback = widget._hit_test(widget.ms_to_x(4500.0), y_red)
    assert isinstance(hit_fallback, Selection)
    assert (hit_fallback.line_id, hit_fallback.word_id, hit_fallback.edge) == (
        "l2",
        None,
        "end",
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
                name="Main",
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
                        end_ms=5000.0,
                        text="world",
                    ),
                ],
            )
        ],
    )
    widget = TimelineWidget(project, History())
    widget.set_preferences(Preferences())
    widget.resize(1168, 300)
    widget.view_start_ms = 0.0
    widget.view_end_ms = 6000.0
    widget.refresh()
    track_view = widget.tracks[0]
    assert track_view.height == TRACK_MIN_H

    # 压到最小高度 80px 时，词条必须严格落在行块底框之内，不越界
    block_top, word_top, word_bottom, block_bottom = widget._lyric_vertical_bands(
        track_view
    )
    assert block_top < word_top < word_bottom <= block_bottom - WORD_BOTTOM_PAD_Y
    assert not widget.grab().isNull()

    # 悬停在红区词边界 -> _hover_edge 指向词边界；移到黄区同一 x -> 切到行边界
    x_edge = widget.ms_to_x(1000.0)
    y_red = (word_top + word_bottom) / 2
    y_yellow = (block_top + word_top) / 2
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(x_edge, y_red),
            button=Qt.MouseButton.NoButton,
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget._hover_edge == Selection("word", 0, "l1", "w1", "start")
    assert widget.cursor().shape() == Qt.CursorShape.SizeHorCursor
    assert not widget.grab().isNull()

    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(x_edge, y_yellow),
            button=Qt.MouseButton.NoButton,
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget._hover_edge == Selection("line", 0, "l1", None, "start")
    assert not widget.grab().isNull()

    # 多选状态下悬停已选行的词边界不显示边界拖拽高亮
    widget.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(x_edge, y_red),
            button=Qt.MouseButton.NoButton,
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget._hover_edge is None
    assert widget.cursor().shape() == Qt.CursorShape.ArrowCursor

    # 离开控件时清除 _hover_edge
    widget.clear_selection()
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(x_edge, y_red),
            button=Qt.MouseButton.NoButton,
            buttons=Qt.MouseButton.NoButton,
        )
    )
    assert widget._hover_edge is not None
    widget.leaveEvent(QEvent(QEvent.Type.Leave))
    assert widget._hover_edge is None
