"""The Export print job window: pick the printer, see whether the build fits it, write the folder."""

from __future__ import annotations
import os

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ..job import BUILTIN_PROFILES, LASER_WRITERS, JobError, MachineProfile, builtin_profile, make_job, write_job
from ..job.boards import BOARDS
from .widgets import ChoiceField

PROFILE_FILTER = "Printer profile (*.json)"


class ExportJobDialog(QDialog):
    def __init__(self, layers, config, name: str, folder: str, store, parent=None):
        super().__init__(parent)
        self.layers, self.config, self.name, self.folder, self.store = layers, config, name, folder, store
        self.job, self.written = None, None
        self.setWindowTitle("Export print job")
        self.setMinimumWidth(460)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 20)
        box.setSpacing(12)

        self.printer = ChoiceField()
        self.printer.setAccessibleName("Printer")
        for key, values in BUILTIN_PROFILES.items():
            self.printer.addItem(values["name"], key)
        self.load_button = QPushButton("Load…")
        self.load_button.setToolTip("Use a printer profile you saved (.json)")
        self.save_button = QPushButton("Save as…")
        self.save_button.setToolTip("Save this printer's profile, to change it in a text editor")
        row = QHBoxLayout()
        row.addWidget(QLabel("Printer"))
        row.addWidget(self.printer, 1)
        row.addWidget(self.load_button)
        row.addWidget(self.save_button)
        box.addLayout(row)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        box.addWidget(self.summary)
        self.laser_on = QCheckBox("Laser on")  # never remembered: every export starts with it off
        self.laser_on.setToolTip("Write the real laser powers into this job")
        box.addWidget(self.laser_on)
        self.laser_note = QLabel()
        self.laser_note.setObjectName("hint")
        self.laser_note.setWordWrap(True)
        box.addWidget(self.laser_note)
        box.addSpacing(6)

        self.cancel_button, self.export_button = QPushButton("Cancel"), QPushButton("Export…")
        self.export_button.setObjectName("primary")
        self.export_button.setDefault(True)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.export_button)
        box.addLayout(row)

        self.cancel_button.clicked.connect(self.reject)
        self.export_button.clicked.connect(self.export)
        self.load_button.clicked.connect(self.load_profile)
        self.save_button.clicked.connect(self.save_profile)
        last = self.store.value("printer", "")
        if last and last not in BUILTIN_PROFILES and os.path.isfile(last):
            self._add_profile(last)
        elif (i := self.printer.findData(last)) >= 0:
            self.printer.setCurrentIndex(i)
        self.printer.currentIndexChanged.connect(self.refresh)
        self.laser_on.toggled.connect(self.refresh)
        self.refresh()

    def machine(self) -> MachineProfile:
        key = self.printer.currentData()
        return builtin_profile(key) if key in BUILTIN_PROFILES else MachineProfile.load(key)

    def refresh(self) -> None:
        self.job = None
        try:
            m = self.machine()
            self.job = make_job(self.layers, self.config, m, self.name, self.laser_on.isChecked())
        except JobError as e:
            self.summary.setText(str(e))
        else:
            minutes = sum(s.seconds for s in self.job.scans) / 60
            self.summary.setText(
                f"{len(self.job.recoats)} powder layers, {len(self.job.scans)} scanned, "
                f"about {max(1, round(minutes))} min of scanning.\n"
                f"Motors: Klipper on {BOARDS[m.board].name}. Laser: {LASER_WRITERS[m.laser.writer].label}."
            )
        self.laser_note.setText(
            "The laser will fire at the powers in your settings."
            if self.laser_on.isChecked()
            else "Laser off: the mirrors move, but every power is written as zero."
        )
        self.export_button.setEnabled(self.job is not None)

    def _add_profile(self, path: str) -> None:
        i = self.printer.findData(path)
        if i < 0:
            self.printer.addItem(os.path.basename(path), path)
            i = self.printer.count() - 1
        self.printer.setCurrentIndex(i)

    def load_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load printer profile", self.folder, PROFILE_FILTER)
        if not path:
            return
        try:
            MachineProfile.load(path)
        except JobError as e:
            QMessageBox.warning(self, "Can't use this profile", str(e))
            return
        self._add_profile(path)
        self.refresh()  # the same file may have been edited since

    def save_profile(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save printer profile", os.path.join(self.folder, "my-printer.json"), PROFILE_FILTER
        )
        if not path:
            return
        try:
            self.machine().save(path)
        except (JobError, OSError) as e:
            QMessageBox.warning(self, "Can't save this profile", str(e))
            return
        self._add_profile(path)

    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export print job", os.path.join(self.folder, f"{self.name}-job"), "Job folder (*)"
        )
        if not path:
            return
        try:
            self.written = write_job(self.job, self.machine(), path)
        except (JobError, OSError) as e:
            QMessageBox.warning(self, "Export failed", str(e))
            return
        self.store.setValue("printer", self.printer.currentData())
        self.accept()
