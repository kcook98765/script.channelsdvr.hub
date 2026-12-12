"""Owner-only drawing primitives; SDK supplied by the caller.

No focus, external properties or SDK getters are memoized. A new XML lifecycle
must reset the memo, even if the logical view is unchanged. Only successful writes
enter the memo; a failing setter discards its previous proof and is retried.
Labels are coalesced per frame so clear/rebind produces only the final value.
"""

# Dedicated Guide rectangles in the Hub WindowXML's 1080i coordinates.
# Shared by cell, hit and artwork presenters, never physical screen pixels.
GRID_LEFT, GRID_WIDTH = 350, 1506
ROW_TOP, ROW_PITCH = 89, 80
AXIS_TOP, AXIS_INSET = 38, 10
GUIDE_TAB_INSET = 64
GUIDE_ROWS = 6
GUIDE_PANEL_TOP = ROW_TOP + GUIDE_ROWS * ROW_PITCH + 8
GUIDE_PANEL_BOTTOM = 1040
GUIDE_POSTER = (76, GUIDE_PANEL_TOP + 20, 236, 354)
GUIDE_NAV_LEFT, GUIDE_NAV_TOP, GUIDE_NAV_STEP, GUIDE_NAV_WIDTH = 392, 32, 180, 172
GUIDE_ACTION_LEFT, GUIDE_ACTION_TOP, GUIDE_ACTION_RIGHT, GUIDE_ACTION_HEIGHT = 76, 970, 1844, 58
GUIDE_STATUS_WIDTH = 498


def guide_inset(region):
    return GUIDE_TAB_INSET if region == 'tabs' else 0


def guide_panel_top(region):
    return ROW_TOP + (GUIDE_ROWS - 1) * ROW_PITCH if region == 'pane' else GUIDE_PANEL_TOP + guide_inset(region)


def guide_poster(region):
    x, _, width, height = GUIDE_POSTER
    return x, guide_panel_top(region) + 20, width, height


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


def draw(window, index, x, y, width, height, text, selected, gap=False, *, gutter=3, caption_top=3):
    image, label = window.pool[index]
    apply = window._render_memo.apply
    apply(image, "setPosition", x, y)
    apply(image, "setWidth", max(1, width - gutter))
    apply(image, "setHeight", height - 3)
    texture = "selected.png" if selected else "gap.png" if gap else "cell.png"
    apply(image, "setImage", window._texture(texture))
    apply(image, "setVisible", True)
    apply(label, "setPosition", x + 8, y + caption_top)
    apply(label, "setWidth", max(1, width - 16))
    apply(label, "setHeight", height - caption_top - 3)
    apply(label, "setLabel", text)
    apply(label, "setVisible", width >= 50)
