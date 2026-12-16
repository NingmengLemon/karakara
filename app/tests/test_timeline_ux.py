from __future__ import annotations

from karakara_app.model import (
    AudioTrack,
    History,
    LyricLine,
    LyricTrack,
    Project,
    Word,
)
from karakara_app.ui.main_window import MainWindow
from karakara_app.ui.timeline import (
    HEADER_W,
    RULER_H,
    ContextMenuRequest,
    Selection,
    TimelineWidget,
)
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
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


# --------------------------------------------------- adjacent edge hit-testing


def test_adjacent_line_and_word_edge_hit_testing(qapp: QApplication) -> None:
    del qapp
    widget = TimelineWidget(_adjacent_project(), History())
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

    # 实操拖拽接缝右侧 2px：拖动的是 l2.start_ms，l1.end_ms 保持不变
    widget.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(seam_x + 2.0, y_mid))
    )
    widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(widget.ms_to_x(3500.0), y_mid),
            modifiers=Qt.KeyboardModifier.AltModifier,
        )
    )
    widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(widget.ms_to_x(3500.0), y_mid),
            buttons=Qt.MouseButton.NoButton,
        )
    )
    lines = widget.project.lyric_tracks[0].lines
    assert lines[0].end_ms == 3000.0
    assert lines[1].start_ms > 3400.0


# ---------------------------------------------- vertical scroll & sticky ruler


def test_vertical_scrolling_with_sticky_ruler_and_compact_min_height(
    qapp: QApplication,
) -> None:
    del qapp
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
    widget.resize(1000, 340)
    widget.refresh()

    # 不会把窗口撑爆
    assert widget.minimumHeight() <= 300
    assert not widget._vscroll.isHidden()
    assert widget._max_scroll_y() > 300.0

    # 缩小视窗以便验证水平平移与垂直滚动互不干扰
    widget.view_start_ms = 0.0
    widget.view_end_ms = 2000.0
    before_start = widget.view_start_ms
    widget.wheelEvent(_wheel_event(QPointF(HEADER_W + 200.0, 120.0), -120))
    assert widget.scroll_y == 0.0
    assert widget.view_start_ms > before_start

    # Shift + 滚轮垂直滚动
    widget.wheelEvent(
        _wheel_event(
            QPointF(HEADER_W + 200.0, 120.0),
            -120,
            modifiers=Qt.KeyboardModifier.ShiftModifier,
        )
    )
    after_shift = widget.scroll_y
    assert after_shift > 0.0

    # 轨道头上直接滚轮也垂直滚动
    widget.wheelEvent(_wheel_event(QPointF(HEADER_W / 2, 120.0), -120))
    assert widget.scroll_y > after_shift

    # 滚到最底后，顶部标尺区域仍不命中被滚上去的轨道；底部歌词轨可正常命中
    widget.set_scroll_y(widget._max_scroll_y())
    assert widget._track_at(RULER_H / 2) is None
    last_track = widget.tracks[-1]
    screen_y = last_track.y - widget.scroll_y + last_track.height / 2
    assert RULER_H < screen_y < widget.height()
    hit_track = widget._track_at(screen_y)
    assert hit_track is not None and hit_track.data.id == "lt2"
    header_hit = widget._track_header_hit(20.0, screen_y)
    assert header_hit is not None and header_hit[1].data.id == "lt2"

    # 渲染冒烟
    pixmap = widget.grab()
    assert not pixmap.isNull()


# ------------------------------------------- context menus & right-drag pan


def test_right_click_context_menus_and_right_drag_pan(qapp: QApplication) -> None:
    del qapp
    project = Project(
        title="Menu Test",
        audio_tracks=[
            AudioTrack(id="a1", name="Mix", path="mix.wav"),
            AudioTrack(id="g1", name="Stems", path="", is_group=True),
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
                ],
            )
        ],
    )
    win = MainWindow(project=project)
    try:
        tl = win.timeline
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
        lyric_y = lyric_view.y + lyric_view.height / 2

        # 1) 右键拖动超过阈值 -> 平移视窗，不弹菜单
        tl.view_start_ms = 0.0
        tl.view_end_ms = 3000.0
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
        tl.view_start_ms = 0.0
        tl.view_end_ms = 10_000.0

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

        # 2) 右键根音频轨道头 -> 含 Separate Audio，不含 Ungroup
        req_audio = _right_click(
            QPointF(40.0, audio_leaf_view.y + audio_leaf_view.height / 2)
        )
        assert req_audio.target_type == "track_header"
        audio_actions = win.build_timeline_context_menu(req_audio).actions()
        assert win.action_separate_audio in audio_actions
        assert win.action_ungroup_audio not in audio_actions

        # 3) 右键音频分组头 -> 含 Ungroup，不含 Separate
        req_group = _right_click(
            QPointF(40.0, audio_group_view.y + audio_group_view.height / 2)
        )
        group_actions = win.build_timeline_context_menu(req_group).actions()
        assert win.action_ungroup_audio in group_actions
        assert win.action_separate_audio not in group_actions

        # 4) 右键歌词轨道头 -> 含 Text Draft / Align All / Track Properties
        req_lyric_hdr = _right_click(QPointF(40.0, lyric_y))
        lyric_hdr_actions = win.build_timeline_context_menu(req_lyric_hdr).actions()
        assert win.action_text_draft in lyric_hdr_actions
        assert win.action_align in lyric_hdr_actions
        assert win.action_track_properties in lyric_hdr_actions

        # 5) 右键词块 -> 选中词并弹出词菜单
        req_word = _right_click(QPointF(tl.ms_to_x(1500.0), lyric_y))
        assert req_word.target_type == "word"
        assert tl.selected_word_id == "w1"
        word_actions = win.build_timeline_context_menu(req_word).actions()
        assert win.action_edit_word in word_actions
        assert win.action_split_word in word_actions

        # 6) 右键单行块 -> 选中行并弹出单行菜单
        req_line = _right_click(QPointF(tl.ms_to_x(5000.0), lyric_y))
        assert req_line.target_type == "line"
        assert tl.selected_line_id == "l2"
        line_actions = win.build_timeline_context_menu(req_line).actions()
        assert win.action_edit_line in line_actions
        assert win.action_align_selected in line_actions

        # 7) 多选状态下右键其中一行 -> 保留多选，弹出批量菜单
        tl.select_lines([("t1", "l1"), ("t1", "l2")], primary_line_id="l1")
        req_multi = _right_click(QPointF(tl.ms_to_x(5000.0), lyric_y))
        assert req_multi.target_type == "line"
        assert tl.is_multi_selected()
        multi_actions = win.build_timeline_context_menu(req_multi).actions()
        assert win.action_delete_line in multi_actions
        assert win.action_lock in multi_actions
        assert win.action_edit_line not in multi_actions

        # 8) 右键空白区 -> 弹出空白区菜单
        req_empty = _right_click(QPointF(tl.ms_to_x(8000.0), lyric_y))
        assert req_empty.target_type == "empty"
        empty_actions = win.build_timeline_context_menu(req_empty).actions()
        assert win.action_add_line in empty_actions
        assert win.action_fit in empty_actions
    finally:
        win.close()
