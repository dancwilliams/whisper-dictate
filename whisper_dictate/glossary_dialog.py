"""UI dialog for managing glossary rules."""

from __future__ import annotations

import re
import tkinter as tk
from functools import partial
from pathlib import Path
from tkinter import BooleanVar, StringVar, Toplevel, filedialog, messagebox, ttk

from whisper_dictate.glossary import (
    GlossaryManager,
    GlossaryRule,
    app_stems,
    as_match_type,
    phonetic_code,
    phonetic_rejection,
    propose_rules,
)
from whisper_dictate.gui_components import configure_treeview_rowheight, px


class GlossaryDialog(Toplevel):
    """Manage glossary rules with add/edit/delete support."""

    def __init__(self, parent: tk.Tk | Toplevel, manager: GlossaryManager):
        super().__init__(parent)
        self.title("Glossary / Custom Dictionary")
        self.transient(parent)
        self.grab_set()
        self.resizable(False, False)

        # Work on a copy so changes are only applied when the user clicks Save
        self.manager = GlossaryManager(GlossaryRule.from_dict(r.to_dict()) for r in manager.rules)
        self.result: GlossaryManager | None = None
        self._sort_col = ""
        self._sort_reverse = False

        self.columnconfigure(0, weight=1)

        ttk.Label(
            self,
            text=(
                "Use triggers to match what you say or what Whisper outputs. "
                "Replacements are inserted into the transcript."
            ),
            wraplength="390p",
            justify="left",
        ).grid(row=0, column=0, sticky="we", padx="9p", pady=("9p", "6p"))

        configure_treeview_rowheight(self)
        self.tree = ttk.Treeview(
            self,
            columns=("trigger", "replacement", "type", "case", "boundary", "apps"),
            show="headings",
            height=8,
        )
        for col, heading, width in (
            ("trigger", "Trigger", 120),
            ("replacement", "Replacement", 135),
            ("type", "Match", 52.5),
            ("case", "Case", 52.5),
            ("boundary", "Whole words", 75),
            ("apps", "Apps", 90),
        ):
            self.tree.heading(col, text=heading, command=partial(self._on_heading, col))
            self.tree.column(col, width=px(self, width), anchor="w")
        self.tree.grid(row=1, column=0, sticky="nsew", padx="9p")

        btns = ttk.Frame(self)
        btns.grid(row=2, column=0, sticky="w", padx="9p", pady="7.5p")

        ttk.Button(btns, text="Add", command=self._on_add).grid(row=0, column=0, padx=(0, "4.5p"))
        ttk.Button(btns, text="Edit", command=self._on_edit).grid(row=0, column=1, padx=(0, "4.5p"))
        ttk.Button(btns, text="Delete", command=self._on_delete).grid(
            row=0, column=2, padx=(0, "4.5p")
        )
        ttk.Button(btns, text="Import CSV", command=self._on_import).grid(
            row=0, column=3, padx=(0, "4.5p")
        )
        ttk.Button(btns, text="Export CSV", command=self._on_export).grid(row=0, column=4)

        actions = ttk.Frame(self)
        actions.grid(row=3, column=0, sticky="e", padx="9p", pady=(0, "9p"))
        ttk.Button(actions, text="Cancel", command=self._on_cancel).grid(
            row=0, column=0, padx=(0, "6p")
        )
        ttk.Button(actions, text="Save", command=self._on_save).grid(row=0, column=1)

        self._refresh_tree()
        self.tree.focus_set()

        self.bind("<Escape>", lambda event: self._on_cancel())

    # ------------------------------------------------------------------
    # Tree helpers
    # ------------------------------------------------------------------
    def _refresh_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, rule in enumerate(self.manager.rules):
            self.tree.insert(
                "",
                "end",
                iid=f"rule-{idx}",
                values=(
                    rule.trigger,
                    rule.replacement,
                    rule.match_type,
                    "Yes" if rule.case_sensitive else "No",
                    "Yes" if rule.word_boundary else "No",
                    ", ".join(rule.apps) or "All",
                ),
            )
        self._sort_tree()

    def _on_heading(self, col: str) -> None:
        self._sort_reverse = col == self._sort_col and not self._sort_reverse
        self._sort_col = col
        self._sort_tree()

    def _sort_tree(self) -> None:
        """Order the rows only: the order of manager.rules decides which rule applies first."""
        if not self._sort_col:
            return
        rows = sorted(
            self.tree.get_children(),
            key=lambda iid: str(self.tree.set(iid, self._sort_col)).casefold(),
            reverse=self._sort_reverse,
        )
        for pos, iid in enumerate(rows):
            self.tree.move(iid, "", pos)

    def _selected_rule(self) -> GlossaryRule | None:
        selection = self.tree.selection()
        if not selection:
            return None
        try:
            idx = int(selection[0].split("-")[-1])
            return self.manager.rules[idx]
        except (IndexError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Button callbacks
    # ------------------------------------------------------------------
    def _on_add(self) -> None:
        dialog = GlossaryRuleDialog(self)
        dialog.wait_window()
        if dialog.result:
            self.manager.upsert_rule(dialog.result)
            self._refresh_tree()

    def _on_edit(self) -> None:
        rule = self._selected_rule()
        if not rule:
            messagebox.showinfo("Glossary", "Select a rule to edit.")
            return
        dialog = GlossaryRuleDialog(self, rule)
        dialog.wait_window()
        if dialog.result:
            self.manager.upsert_rule(dialog.result)
            self._refresh_tree()

    def _on_delete(self) -> None:
        rule = self._selected_rule()
        if not rule:
            messagebox.showinfo("Glossary", "Select a rule to delete.")
            return
        if messagebox.askyesno("Delete rule", f"Remove '{rule.trigger}'?"):
            self.manager.remove_rule(rule.trigger)
            self._refresh_tree()

    def _on_import(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Import glossary CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8")
            self.manager.import_csv(text)
            self._refresh_tree()
        except (OSError, UnicodeDecodeError, ValueError) as e:
            # OSError: File access errors
            # UnicodeDecodeError: Invalid UTF-8 encoding
            # ValueError: Invalid CSV format from import_csv
            messagebox.showerror("Import glossary", f"Could not import: {e}")

    def _on_export(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Export glossary CSV",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            Path(path).write_text(self.manager.export_csv(), encoding="utf-8")
            messagebox.showinfo("Export glossary", f"Saved to {path}")
        except (OSError, UnicodeEncodeError) as e:
            # OSError: File write errors (permission, disk space, etc.)
            # UnicodeEncodeError: Invalid character encoding
            messagebox.showerror("Export glossary", f"Could not export: {e}")

    def _on_save(self) -> None:
        self.result = self.manager
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()


class GlossaryRuleDialog(Toplevel):
    """Add or edit a single glossary rule."""

    def __init__(self, parent: tk.Tk | Toplevel, rule: GlossaryRule | None = None):
        super().__init__(parent)
        self.title("Glossary Rule")
        self.transient(parent)
        self.grab_set()
        self.resizable(False, False)

        self.result: GlossaryRule | None = None

        self.var_trigger = StringVar(value=rule.trigger if rule else "")
        self.var_replacement = StringVar(value=rule.replacement if rule else "")
        self.var_match_type = StringVar(value=rule.match_type if rule else "phrase")
        self.var_case_sensitive = BooleanVar(value=rule.case_sensitive if rule else False)
        self.var_word_boundary = BooleanVar(value=rule.word_boundary if rule else True)
        # Description can be missing when creating a new rule
        self.var_description = StringVar(
            value=rule.description if rule and rule.description else ""
        )
        self.var_apps = StringVar(value=", ".join(rule.apps) if rule else "")

        frame = ttk.Frame(self, padding="9p")
        frame.grid(row=0, column=0, sticky="nsew")

        ttk.Label(frame, text="Trigger (what you say or see)").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.var_trigger, width=46).grid(
            row=1, column=0, sticky="we", pady=(0, "6p")
        )

        ttk.Label(frame, text="Replacement (what should appear)").grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.var_replacement, width=46).grid(
            row=3, column=0, sticky="we", pady=(0, "6p")
        )

        opts = ttk.Frame(frame)
        opts.grid(row=4, column=0, sticky="we", pady=("3p", "3p"))
        ttk.Label(opts, text="Match type:").grid(row=0, column=0, sticky="w")
        cmb = ttk.Combobox(
            opts,
            textvariable=self.var_match_type,
            values=["word", "phrase", "regex", "phonetic"],
            state="readonly",
            width=10,
        )
        cmb.grid(row=0, column=1, padx=("4.5p", "13.5p"))
        ttk.Checkbutton(opts, text="Case sensitive", variable=self.var_case_sensitive).grid(
            row=0, column=2, padx=(0, "9p")
        )
        ttk.Checkbutton(opts, text="Whole words only", variable=self.var_word_boundary).grid(
            row=0, column=3
        )

        # A phonetic rule matches on sound, so the spelling options do not apply.
        self.lbl_phonetic = ttk.Label(frame, text="", wraplength="322.5p", foreground="gray")
        self.lbl_phonetic.grid(row=7, column=0, sticky="w", pady=(0, "4.5p"))
        self.var_match_type.trace_add("write", lambda *_a: self._describe_phonetic())
        self.var_trigger.trace_add("write", lambda *_a: self._describe_phonetic())
        self._describe_phonetic()

        ttk.Label(frame, text="Description (optional)").grid(row=5, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.var_description, width=46).grid(
            row=6, column=0, sticky="we", pady=(0, "7.5p")
        )

        ttk.Label(
            frame, text="Only in apps (blank for everywhere), e.g. code, windowsterminal"
        ).grid(row=8, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.var_apps, width=46).grid(
            row=9, column=0, sticky="we", pady=(0, "7.5p")
        )

        actions = ttk.Frame(frame)
        actions.grid(row=10, column=0, sticky="e")
        ttk.Button(actions, text="Cancel", command=self._on_cancel).grid(
            row=0, column=0, padx=(0, "6p")
        )
        ttk.Button(actions, text="Save", command=self._on_save).grid(row=0, column=1)

        self.bind("<Escape>", lambda event: self._on_cancel())
        self.bind("<Return>", lambda event: self._on_save())

    def _describe_phonetic(self) -> None:
        """Show what a phonetic rule would match on, or why it is refused."""
        if self.var_match_type.get() != "phonetic":
            self.lbl_phonetic.config(text="")
            return
        trigger = self.var_trigger.get().strip()
        if not trigger:
            self.lbl_phonetic.config(text="Matches on sound rather than spelling.")
            return
        reason = phonetic_rejection(trigger)
        if reason:
            self.lbl_phonetic.config(text=reason)
        else:
            self.lbl_phonetic.config(
                text=f"Matches anything that sounds like this (code {phonetic_code(trigger)})."
            )

    def _on_save(self) -> None:
        trigger = self.var_trigger.get().strip()
        replacement = self.var_replacement.get().strip()
        if not trigger or not replacement:
            messagebox.showerror("Glossary", "Trigger and replacement are required.")
            return
        if self.var_match_type.get() == "phonetic":
            reason = phonetic_rejection(trigger)
            if reason:
                messagebox.showerror("Glossary", reason)
                return
        if self.var_match_type.get() == "regex":
            try:
                re.compile(trigger)
            except re.error as e:
                messagebox.showerror("Glossary", f"Not a valid regular expression: {e}")
                return
        self.result = GlossaryRule(
            trigger=trigger,
            replacement=replacement,
            match_type=as_match_type(self.var_match_type.get()),
            case_sensitive=bool(self.var_case_sensitive.get()),
            word_boundary=bool(self.var_word_boundary.get()),
            description=self.var_description.get().strip() or None,
            apps=app_stems(self.var_apps.get().split(",")),
        )
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()


class CorrectionDialog(Toplevel):
    """Fix the last dictation by hand. The fix is banked as a training label,
    and the changed words can also become glossary rules."""

    def __init__(self, parent: tk.Tk | Toplevel, heard: str, final: str = ""):
        super().__init__(parent)
        self.title("Fix last dictation")
        # Not transient and no grab: the main window is usually withdrawn when
        # this opens from the pill, and Tk hides transients with their master
        # while the grab lives on, which leaves the pill menu dead.
        self.heard = heard
        self.result: tuple[str, list[GlossaryRule], bool] | None = None
        self._choices: list[tuple[BooleanVar, GlossaryRule]] = []
        self.cleanup_wrong = BooleanVar(value=False)

        self.columnconfigure(0, weight=1)
        ttk.Label(
            self,
            text=(
                "Fix only the misheard words. Leave punctuation and filler as "
                "Whisper wrote them; the fix is kept as training data."
            ),
            wraplength="390p",
            justify="left",
        ).grid(row=0, column=0, sticky="we", padx="9p", pady=("9p", "6p"))
        ttk.Label(self, text="Heard by Whisper").grid(row=1, column=0, sticky="w", padx="9p")

        self.text = tk.Text(self, width=60, height=6, wrap="word")
        self.text.insert("1.0", heard)
        self.text.edit_modified(False)
        self.text.bind("<<Modified>>", lambda _event: self._on_edit())
        self.text.grid(row=2, column=0, sticky="nsew", padx="9p")

        row = 3
        # Wrong words in the box are Whisper's; a wrong gray line under a
        # right box is the cleanup step's.
        if final and final != heard:
            ttk.Label(
                self,
                text=f"Pasted after cleanup: {final}",
                wraplength="390p",
                justify="left",
                foreground="gray",
            ).grid(row=row, column=0, sticky="we", padx="9p", pady=("6p", 0))
            ttk.Checkbutton(
                self,
                text="Cleanup was wrong",
                variable=self.cleanup_wrong,
                command=self._on_edit,
            ).grid(row=row + 1, column=0, sticky="w", padx="9p")
            row += 2

        ttk.Button(self, text="Find corrections", command=self._on_find).grid(
            row=row, column=0, sticky="w", padx="9p", pady="7.5p"
        )

        self.choices = ttk.Frame(self)
        self.choices.grid(row=row + 1, column=0, sticky="we", padx="9p")

        actions = ttk.Frame(self)
        actions.grid(row=row + 2, column=0, sticky="e", padx="9p", pady="9p")
        ttk.Button(actions, text="Cancel", command=self._on_cancel).grid(
            row=0, column=0, padx=(0, "6p")
        )
        self.save_button = ttk.Button(actions, text="Save", command=self._on_save, state="disabled")
        self.save_button.grid(row=0, column=1)

        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        # Only once the window is mapped. Forcing focus before that leaves Tk
        # thinking it has focus while Windows disagrees, and the dialog then
        # ignores clicks until focus leaves and comes back.
        self.after(100, self._take_focus)

    def _take_focus(self) -> None:
        if not self.winfo_exists():
            return
        self.lift()
        self.focus_force()
        self.text.focus_set()

    def _typed(self) -> str:
        return self.text.get("1.0", "end").strip()

    def _on_edit(self) -> None:
        changed = self._typed() != self.heard or self.cleanup_wrong.get()
        self.save_button.configure(state="normal" if changed else "disabled")
        self.text.edit_modified(False)

    def _on_find(self) -> None:
        for child in self.choices.winfo_children():
            child.destroy()
        self._choices = []
        for rule in propose_rules(self.heard, self._typed()):
            # Unticked: most fixes are mishearings, and a rule made from one
            # of those does more harm than the mishearing did.
            var = BooleanVar(value=False)
            ttk.Checkbutton(
                self.choices, text=f"{rule.trigger}  →  {rule.replacement}", variable=var
            ).pack(anchor="w")
            self._choices.append((var, rule))
        if not self._choices:
            ttk.Label(self.choices, text="No word changes found.").pack(anchor="w")

    def _on_save(self) -> None:
        self.result = (
            self._typed(),
            [rule for var, rule in self._choices if var.get()],
            self.cleanup_wrong.get(),
        )
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()
