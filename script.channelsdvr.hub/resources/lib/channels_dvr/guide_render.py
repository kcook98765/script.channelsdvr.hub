"""Owner-only drawing primitives; SDK supplied by the caller.

No focus, external properties or SDK getters are memoized. A new XML lifecycle
must reset the memo, even if the logical view is unchanged. Only successful writes
enter the memo; a failing setter discards its previous proof and is retried.
Labels are coalesced per frame so clear/rebind produces only the final value.
"""

# Dedicated Guide rectangles in the Hub WindowXML's 1080i coordinates.
# Shared by cell, hit and artwork presenters, never physical screen pixels.
GRID_LEFT, GRID_WIDTH = 350, 1506
ROW_TOP, ROW_PITCH = 89, 88
ROW_STATION_HEIGHT = ROW_PITCH - 2
ROW_STATION_NAME_Y = (ROW_PITCH - 62) // 2
ROW_STATION_SOURCE_Y = ROW_STATION_NAME_Y + 34
ROW_LANE_PITCH = ROW_PITCH // 2 - 1
ROW_CAPTION_TOP = (ROW_PITCH - 36) // 2
AXIS_TOP, AXIS_INSET = 38, 10
GUIDE_TAB_INSET = 64
GUIDE_ROWS = 6
GUIDE_PANEL_TOP = ROW_TOP + GUIDE_ROWS * ROW_PITCH + 8
GUIDE_PANEL_BOTTOM = 1040
GUIDE_POSTER = (76, GUIDE_PANEL_TOP + 20, 236, 354)
GUIDE_NAV_LEFT, GUIDE_NAV_TOP, GUIDE_NAV_STEP, GUIDE_NAV_WIDTH = 392, 32, 180, 172
GUIDE_ACTION_LEFT, GUIDE_ACTION_TOP, GUIDE_ACTION_RIGHT, GUIDE_ACTION_HEIGHT = 76, 970, 1844, 58
GUIDE_STATUS_WIDTH = 498
GUIDE_STATION_LOGO = 161
JOB_ICON_SIZE = 22


def guide_inset(region):
    return GUIDE_TAB_INSET if region == 'tabs' else 0


def guide_panel_top(region):
    return ROW_TOP + (GUIDE_ROWS - 1) * ROW_PITCH if region == 'pane' else GUIDE_PANEL_TOP + guide_inset(region)


def guide_station_logo(region):
    return 1334, guide_panel_top(region) + 148


def guide_poster(region):
    x, _, width, height = GUIDE_POSTER
    y = guide_panel_top(region) + 20
    # The tabs retain all six rows and the footer. Reduce only that
    # region's poster if needed instead of cropping or stretching it.
    available = GUIDE_PANEL_BOTTOM - y - 20
    if available < height:
        units = available // 3
        width, height = 2 * units, 3 * units
    return x, y, width, height


class RenderMemo:
    def __init__(self):
        self.reset()

    def reset(self):
        self.context = None
        self.controls = {}
        self.values = {}
        self.labels: dict[int, str] | None = None

    def begin(self, context):
        if self.context != context:
            self.reset()
            self.context = context
        self.labels = {}

    def apply(self, control, method, *args):
        key = (control, method)
        if key in self.values and self.values[key] == args:
            return
        self.values.pop(key, None)
        getattr(control, method)(*args)
        self.values[key] = args

    def best_effort(self, control, method, *args):
        """Optional presentation only. apply already revokes a failed proof."""
        try:
            self.apply(control, method, *args)
            return True
        except Exception:
            return False

    def label(self, window, sdk, control_id, text):
        if self.labels is not None:
            self.labels[control_id] = text
            return
        control = self.controls.get(control_id)
        if control is None:
            control = window.getControl(control_id)
            self.controls[control_id] = control
        if isinstance(control, sdk.ControlLabel):
            self.apply(control, "setLabel", text)

    def finish(self, window, sdk):
        labels, self.labels = self.labels, None
        if labels is None:
            return
        for control_id, text in labels.items():
            self.label(window, sdk, control_id, text)


def ensure_pool(window, sdk, count):
    window._visible_count = count
    added = []
    while len(window.pool) < count:
        image = sdk.ControlImage(0, 0, 1, 1, window._texture("cell.png"))
        label = sdk.ControlLabel(0, 0, 1, 1, "", font="font13", textColor="FFFFFFFF")
        icon = sdk.ControlImage(0, 0, JOB_ICON_SIZE, JOB_ICON_SIZE,
                                window._texture_file("guide-record-dot.png"))
        window.pool.append((image, label))
        window._guide_job_icons.append(icon)
        added.extend((image, label, icon))
    if added:
        window.addControls(added)
    apply = window._render_memo.apply
    for index, (image, label) in enumerate(window.pool[count:], count):
        apply(image, "setVisible", False)
        apply(label, "setVisible", False)
        apply(window._guide_job_icons[index], "setVisible", False)


def draw(window, index, x, y, width, height, text, selected, gap=False, *, gutter=3, caption_top=3, job_icon=None):
    label_inset = JOB_ICON_SIZE + 6 if job_icon else 0
    image, label = window.pool[index]
    apply = window._render_memo.apply
    apply(image, "setPosition", x, y)
    apply(image, "setWidth", max(1, width - gutter))
    apply(image, "setHeight", height - 3)
    texture = "selected.png" if selected else "gap.png" if gap else "cell.png"
    apply(image, "setImage", window._texture(texture))
    apply(image, "setVisible", True)
    apply(label, "setPosition", x + 8 + label_inset, y + caption_top)
    apply(label, "setWidth", max(1, width - 16 - label_inset))
    apply(label, "setHeight", height - caption_top - 3)
    apply(label, "setLabel", text)
    apply(label, "setVisible", width - label_inset >= 50)
    icons = getattr(window, "_guide_job_icons", ())
    if index < len(icons):
        icon = icons[index]
        if job_icon:
            apply(icon, "setPosition", x + 8, y + caption_top + 2)
            apply(icon, "setImage", window._texture_file(job_icon))
        apply(icon, "setVisible", bool(job_icon))
