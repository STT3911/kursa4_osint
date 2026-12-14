"""The light aqua desktop appearance, kept in source control with the app."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font, ttk


BACKGROUND = "#dff5f7"
SURFACE = "#f7fbfd"
FIELD = "#f2f7fb"
TEXT = "#344f58"
MUTED = "#667e88"
BORDER = "#bad4db"
ACCENT = "#24bcb7"


class DesktopTheme:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.images: list[tk.PhotoImage] = []
        self.style = ttk.Style(root)
        if "osint_light" not in self.style.theme_names():
            self.style.theme_create("osint_light", parent="clam")
        self.style.theme_use("osint_light")
        root.configure(background=BACKGROUND)
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            font.nametofont(name, root=root).configure(family="Segoe UI", size=9)
        font.nametofont("TkHeadingFont", root=root).configure(
            family="Segoe UI", size=9, weight="bold"
        )
        for option, value in {
            "*Text.background": SURFACE,
            "*Text.foreground": TEXT,
            "*Text.insertBackground": TEXT,
            "*Text.selectBackground": "#b3e5e6",
            "*Text.selectForeground": TEXT,
            "*TCombobox*Listbox.background": SURFACE,
            "*TCombobox*Listbox.foreground": TEXT,
            "*TCombobox*Listbox.selectBackground": "#b3e5e6",
            "*TCombobox*Listbox.selectForeground": TEXT,
        }.items():
            root.option_add(option, value)

        style = self.style
        style.configure(".", background=BACKGROUND, foreground=TEXT, font=("Segoe UI", 9))
        style.configure("TFrame", background=BACKGROUND)
        style.configure("TLabel", background=BACKGROUND, foreground=TEXT)
        style.configure("Panel.TFrame", background=SURFACE)
        style.configure("Panel.TLabel", background=SURFACE, foreground=TEXT)
        style.configure("TLabelframe", background=SURFACE, bordercolor=BORDER,
                        lightcolor=SURFACE, darkcolor=SURFACE, relief="flat", borderwidth=1)
        style.configure("TLabelframe.Label", background=BACKGROUND, foreground=TEXT,
                        font=("Segoe UI", 11))
        style.configure("TNotebook", background=BACKGROUND, bordercolor=BORDER,
                        lightcolor=BACKGROUND, darkcolor=BACKGROUND, tabmargins=(0, 7, 0, 0))
        style.configure("TNotebook.Tab", background="#eff9fb", foreground=MUTED,
                        padding=(20, 12), font=("Segoe UI", 9, "bold"), bordercolor=BORDER)
        style.map("TNotebook.Tab", background=[("selected", BACKGROUND), ("active", "#e8f7f9")],
                  foreground=[("selected", "#169c9a"), ("active", TEXT)],
                  padding=[("selected", (20, 12))])
        for widget_style in ("TEntry", "TCombobox", "TSpinbox"):
            style.configure(widget_style, fieldbackground=FIELD, background=FIELD,
                            foreground=TEXT, bordercolor=BORDER, lightcolor=FIELD,
                            darkcolor=FIELD, arrowcolor=MUTED, padding=(7, 5), borderwidth=1)
            style.map(widget_style,
                      fieldbackground=[("disabled", "#e7eff2"), ("readonly", FIELD)],
                      foreground=[("disabled", MUTED), ("readonly", TEXT)],
                      bordercolor=[("focus", "#72b7c5"), ("!focus", BORDER)],
                      selectbackground=[("!disabled", "#b3e5e6")],
                      selectforeground=[("!disabled", TEXT)])
        style.configure("TCheckbutton", background=BACKGROUND, foreground=TEXT,
                        indicatorbackground=SURFACE, indicatorforeground=ACCENT, padding=3)
        style.map("TCheckbutton", background=[("active", BACKGROUND)],
                  foreground=[("disabled", MUTED)])
        style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE,
                        foreground=TEXT, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, rowheight=25, borderwidth=1)
        style.configure("Treeview.Heading", background="#d4eff3", foreground=TEXT,
                        font=("Segoe UI", 9, "bold"), padding=(7, 6),
                        bordercolor="#c5e1e6", lightcolor="#d4eff3", darkcolor="#d4eff3")
        style.map("Treeview", background=[("selected", "#b3e5e6")],
                  foreground=[("selected", TEXT)])
        style.map("Treeview.Heading", background=[("active", "#c2e8ec")])
        for widget_style in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(widget_style, background="#c0e0e5", troughcolor=FIELD,
                            bordercolor=BACKGROUND, arrowcolor=MUTED,
                            lightcolor="#c0e0e5", darkcolor="#c0e0e5", arrowsize=13)
            style.map(widget_style, background=[("active", "#8ecbd1")])
        style.configure("TPanedwindow", background=BACKGROUND)
        style.configure("TSeparator", background=BORDER)

        style.configure("TButton", background=ACCENT, foreground="#ffffff",
                        lightcolor=ACCENT, darkcolor=ACCENT, bordercolor=ACCENT,
                        font=("Segoe UI", 9, "bold"), padding=(12, 6), borderwidth=0,
                        relief="flat", anchor="center", width=0)
        style.map("TButton", background=[("disabled", "#c9dadd"), ("pressed", "#169f9c"),
                                          ("active", "#31c8c2")],
                  foreground=[("disabled", MUTED), ("!disabled", "#ffffff")])
        self._button("Primary.TButton", ACCENT, "#31c8c2", "#169f9c")
        self._button("Start.TButton", "#8c9b50", "#9ba85f", "#798840")
        self._button("Export.TButton", "#dc6c53", "#e67c65", "#c65b44")
        self._button("Report.TButton", "#2e7e91", "#3d90a2", "#246b7e")
        self._button("Secondary.TButton", "#c8e8ec", "#b9dfe4", "#a9d2d9", TEXT)

    @staticmethod
    def _rounded_rectangle(image: tk.PhotoImage, box: tuple[int, int, int, int],
                           radius: int, color: str) -> None:
        x0, y0, x1, y1 = box
        for y in range(y0, y1):
            distance = max(y0 + radius - y - 0.5, y - (y1 - radius) + 0.5, 0)
            inset = math.ceil(radius - math.sqrt(max(radius * radius - distance * distance, 0)))
            image.put(color, to=(x0 + inset, y, x1 - inset, y + 1))

    def _button_image(self, color: str) -> tk.PhotoImage:
        image = tk.PhotoImage(master=self.root, width=48, height=37)
        self._rounded_rectangle(image, (3, 5, 48, 36), 7, "#bad6db")
        self._rounded_rectangle(image, (0, 1, 45, 32), 7, color)
        self.images.append(image)
        return image

    def _button(self, name: str, normal: str, hover: str, pressed: str,
                foreground: str = "#ffffff") -> None:
        images = [self._button_image(color) for color in (normal, hover, pressed, "#c9dadd")]
        element = name + ".rounded"
        self.style.element_create(element, "image", images[0],
                                  ("disabled", images[3]), ("pressed", images[2]),
                                  ("active", images[1]), ("focus", images[1]),
                                  border=(9, 10, 12, 12), sticky="nsew")
        self.style.layout(name, [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})
            ]})
        ]})])
        self.style.configure(name, foreground=foreground, background=BACKGROUND,
                             font=("Segoe UI", 9, "bold"), padding=(13, 8, 16, 11),
                             anchor="center", width=0)
        self.style.map(name, foreground=[("disabled", MUTED), ("!disabled", foreground)])

    def style_widgets(self, parent: tk.Misc, panel: bool = False) -> None:
        """Color classic Tk text widgets and labels inside light content panels."""
        for widget in parent.winfo_children():
            inside_panel = panel or isinstance(widget, ttk.LabelFrame)
            if isinstance(widget, ttk.Label) and panel:
                widget.configure(style="Panel.TLabel")
            elif isinstance(widget, ttk.Frame) and panel:
                widget.configure(style="Panel.TFrame")
            elif isinstance(widget, tk.Text):
                widget.configure(background=SURFACE, foreground=TEXT, insertbackground=TEXT,
                                 selectbackground="#b3e5e6", selectforeground=TEXT,
                                 relief="flat", borderwidth=0, highlightthickness=1,
                                 highlightbackground=BORDER, highlightcolor="#72b7c5",
                                 padx=10, pady=8, font=("Segoe UI", 9))
            elif isinstance(widget, tk.Scrollbar):
                widget.configure(background="#c0e0e5", activebackground="#8ecbd1",
                                 troughcolor=FIELD, borderwidth=0, relief="flat", width=13)
            elif isinstance(widget, tk.Frame):
                widget.configure(background=SURFACE if inside_panel else BACKGROUND)
            self.style_widgets(widget, inside_panel)

