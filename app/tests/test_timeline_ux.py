from __future__ import annotations

from karakara_app.i18n import tr
from karakara_app.model import (
    AudioTrack,
    History,
    LyricLine,
    LyricTrack,
    Project,
    Word,
)
from karakara_app.preferences import Preferences
from karakara_app.ui.main_window import MainWindow
from karakara_app.ui.timeline import (
    HEADER_W,
    RULER_H,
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
    y_mid = track_view.y + track_view.height / 2

    seam_x = widget.ms_to_x(3000.0)
    # 接缝左侧 2px -> 左侧行 l1 的右边界
    hit_left = widget._hit_test(seam_x - 2.0, y_mid)
    assert isinstance(hit_left, Selection)
    assert (hit_left.line_id, hit_left.edge) == ("l1", "end")

    # 接缝右侧 2px -> 右侧行 l2 的左边界（不再误抓 l1.end）
    hit_right = widget._hit_test(seam_x + 2.0, y_mid)
    assert isinstance(hit_right, Selection)
    assert (hit_right.line_id, hit_right.edge) == ("l2", "start")

    # 恰好压在正中接缝像素：优先已选中行
    widget.select_line("l2")
    hit_center_l2 = widget._hit_test(seam_x, y_mid)
    assert isinstance(hit_center_l2, Selection)
    assert (hit_center_l2.line_id, hit_center_l2.edge) == ("l2", "start")

    widget.select_line("l1")
    hit_center_l1 = widget._hit_test(seam_x, y_mid)
    assert isinstance(hit_center_l1, Selection)
    assert (hit_center_l1.line_id, hit_center_l1.edge) == ("l1", "end")

    # 相邻词 w1 [1000,2000] 与 w2 [2000,3000] 接缝同理
    word_seam_x = widget.ms_to_x(2000.0)
    hit_w_left = widget._hit_test(word_seam_x - 2.0, y_mid)
    assert isinstance(hit_w_left, Selection)
    assert (hit_w_left.word_id, hit_w_left.edge) == ("w1", "end")

    hit_w_right = widget._hit_test(word_seam_x + 2.0, y_mid)
    assert isinstance(hit_w_right, Selection)
    assert (hit_w_right.word_id, hit_w_right.edge) == ("w2", "start")

    widget.select_word("l1", "w2")
    hit_w_center = widget._hit_test(word_seam_x, y_mid)
    assert isinstance(hit_w_center, Selection)
    assert (hit_w_center.word_id, hit_w_center.edge) == ("w2", "start")

    # 窄块 l3 [6000,6080]（8px 宽）：靠近右边界 2px 时命中 end 而非 start
    narrow_right_x = widget.ms_to_x(6060.0)
    hit_narrow = widget._hit_test(narrow_right_x, y_mid)
    assert isinstance(hit_narrow, Selection)
    assert (hit_narrow.line_id, hit_narrow.edge) == ("l3", "end")

    # 实操拖拽行接缝右侧 2px：拖动的是 l2.start_ms，l1.end_ms 保持不变
    press_line = QPointF(seam_x + 2.0, y_mid)
    release_line = QPointF(seam_x + 2.0 + 50.0, y_mid)  # +500ms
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
    press_word = QPointF(word_seam_x + 2.0, y_mid)
    release_word = QPointF(word_seam_x + 2.0 + 40.0, y_mid)  # +400ms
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

        # 1) QContextMenuEvent 必须被 TimelineWidget 消费，避免冒泡给 MainWindow 弹出 Transport 菜单
        ctx_event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, QPoint(300, 200), QPoint(300, 200)
        )
        ctx_event.ignore()
        QApplication.sendEvent(tl, ctx_event)
        assert ctx_event.isAccepted()

        lyric_view = next(t for t in tl.tracks if t.kind == "lyric")
        lyric_y = lyric_view.y + lyric_view.height / 2

        # 2) 右键拖动超过阈值 -> 平移视窗，不弹菜单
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
        assert requests == []
        assert tl.view_start_ms > 0.0

        # 3) 标尺上右键、或从轨道头右键拖离都不应弹出菜单
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(HEADER_W + 50.0, RULER_H / 2),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.RightButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(HEADER_W + 50.0, lyric_y),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert requests == []

        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(40.0, lyric_y),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.RightButton,
            )
        )
        tl.mouseMoveEvent(
            _mouse_event(
                QEvent.Type.MouseMove,
                QPointF(300.0, lyric_y),
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.RightButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(300.0, lyric_y),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert requests == []

        # 4) 左键拖拽进行中按右键并释放，不弹菜单也不破坏左键拖拽
        tl.view_start_ms = 0.0
        tl.view_end_ms = 10_000.0
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress, QPointF(tl.ms_to_x(5000.0), lyric_y)
            )
        )
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(tl.ms_to_x(5000.0), lyric_y),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(tl.ms_to_x(5000.0), lyric_y),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.LeftButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(tl.ms_to_x(5000.0), lyric_y),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        assert requests == []

        # 5) 中键按下期间再按右键，释放中键不会触发右键菜单
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(tl.ms_to_x(8000.0), lyric_y),
                button=Qt.MouseButton.MiddleButton,
                buttons=Qt.MouseButton.MiddleButton,
            )
        )
        tl.mousePressEvent(
            _mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(tl.ms_to_x(8000.0), lyric_y),
                button=Qt.MouseButton.RightButton,
                buttons=Qt.MouseButton.MiddleButton | Qt.MouseButton.RightButton,
            )
        )
        tl.mouseReleaseEvent(
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(tl.ms_to_x(8000.0), lyric_y),
                button=Qt.MouseButton.MiddleButton,
                buttons=Qt.MouseButton.RightButton,
            )
        )
        assert requests == []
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
            tl.mousePressEvent(
                _mouse_event(
                    QEvent.Type.MouseButtonPress,
                    pos,
                    button=Qt.MouseButton.RightButton,
                    buttons=Qt.MouseButton.RightButton,
                )
            )
            tl.mouseReleaseEvent(
                _mouse_event(
                    QEvent.Type.MouseButtonRelease,
                    pos,
                    button=Qt.MouseButton.RightButton,
                    buttons=Qt.MouseButton.NoButton,
                )
            )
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

        # 5) 词块右键 -> 选中词；随后右键同一行的行边界 -> 清除陈旧 selected_word_id
        req_word = _right_click(QPointF(tl.ms_to_x(1500.0), lyric_y))
        assert req_word.target_type == "word"
        assert tl.selected_word_id == "w1"
        word_menu = win.build_timeline_context_menu(req_word)
        assert win.action_edit_word in word_menu.actions()
        word_menu.deleteLater()

        req_line_edge = _right_click(QPointF(tl.ms_to_x(1000.0), lyric_y))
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
