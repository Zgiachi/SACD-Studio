"""Shared ttk.Treeview and scrollbar styling helper matching the dark-studio palette."""

from tkinter import ttk

from sacd_studio.ui.theme import BG_HEADER, BG_TABLE, BTN_SEC, TEXT_MAIN


def configure_treeview_style(root) -> None:
    style = ttk.Style(root)
    style.theme_use("clam")
    style.layout("Studio.Treeview", [("Studio.Treeview.treearea", {"sticky": "nswe"})])
    style.configure(
        "Studio.Treeview",
        background=BG_TABLE,
        foreground=TEXT_MAIN,
        fieldbackground=BG_TABLE,
        bordercolor=BG_TABLE,
        lightcolor=BG_TABLE,
        darkcolor=BG_TABLE,
        borderwidth=0,
        relief="flat",
        rowheight=31,
        font=("Segoe UI", 10),
    )
    style.configure(
        "Studio.Treeview.Heading",
        background=BG_HEADER,
        foreground="#cbd5e1",
        bordercolor=BG_HEADER,
        lightcolor=BG_HEADER,
        darkcolor=BG_HEADER,
        borderwidth=0,
        relief="flat",
        padding=(8, 7),
        font=("Segoe UI", 9, "bold"),
    )
    style.map("Studio.Treeview", background=[("selected", "#1e3a5f")], foreground=[("selected", "#ffffff")])
    style.map("Studio.Treeview.Heading", background=[("active", "#262e42")])
    style.configure(
        "Studio.Vertical.TScrollbar",
        background=BTN_SEC,
        troughcolor=BG_TABLE,
        bordercolor=BG_TABLE,
        lightcolor=BG_TABLE,
        darkcolor=BG_TABLE,
        borderwidth=0,
        arrowsize=0,
    )
