# Copyright (C) 2021-2024 Himadri Sekhar Basu <hsb10@iitbbs.ac.in>
# 
# This file is part of LeapTime Manager.
# 
# LeapTime Manager is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# 
# LeapTime Manager is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
# 
# You should have received a copy of the GNU General Public License
# along with LeapTime Manager. If not, see <http://www.gnu.org/licenses/>
# or write to the Free Software Foundation, Inc., 51 Franklin Street,
# Fifth Floor, Boston, MA 02110-1301, USA..
# 
# Author: Himadri Sekhar Basu <hsb10@iitbbs.ac.in>
#
# A shameless partial rip-off from MintBackup tool

# import the necessary modules!
import apt_pkg
import gettext
import gi
import locale
import logging
import os
from datetime import datetime
from pathlib import Path
import subprocess
import aptdaemon.client
import aptdaemon.errors

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
from aptdaemon.enums import *
from aptdaemon.gtk3widgets import (AptConfirmDialog, AptErrorDialog,
								   AptProgressDialog, AptStatusIcon)

# imports from current package
from LeaptimeManager.cli_args import APP, LOCALE_DIR
from LeaptimeManager.database_rw import appbackup_db
from LeaptimeManager.appBackup_backend import AppBackup_backend
from LeaptimeManager.schedule_editor import ScheduleEditor
from LeaptimeManager.apt_schedule import AptSchedule, PROFILE_ID, describe_status, policy_text
from LeaptimeManager.dialogs import show_message, delete_confirm

# i18n
locale.bindtextdomain(APP, LOCALE_DIR)
gettext.bindtextdomain(APP, LOCALE_DIR)
gettext.textdomain(APP)
_ = gettext.gettext

# logger
module_logger = logging.getLogger('LeaptimeManager.appBackup')

# Constants
COL_ID, COL_NAME, COL_CREATED, COL_SCHEDULE, COL_LOCATION, COL_KIND, COL_PATH = range(7)

class AppBackup():
	
	def __init__(self, builder, window, stack, edit_button, browse_button, remove_button) -> None:
		module_logger.info("Initializing App backup module...")
		self.builder = builder
		self.window = window
		self.stack = stack
		self.db_manager = appbackup_db()
		self.backup_manager = AppBackup_backend()
		self.add_button = builder.get_object("add_button")
		self.restore_button = builder.get_object("restore_button")
		self.destination = builder.get_object("filechooserbutton_package_dest")
		self.editing_schedule = False

		# Acivate action buttons
		self.edit_button = edit_button
		self.browse_button = browse_button
		self.remove_button = remove_button
		
		# Existing backup list treeview
		self.allbackup_tree = self.builder.get_object("treeview_all_appbackup_list")
		for title, index in [(_("Name"), COL_NAME), (_("Created"), COL_CREATED),
		                     (_("Schedule"), COL_SCHEDULE), (_("Location"), COL_LOCATION)]:
			column = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=index)
			column.set_sort_column_id(index)
			column.set_resizable(True)
			self.allbackup_tree.append_column(column)

		self.schedule = AptSchedule()
		self.model = Gtk.TreeStore(str, str, str, str, str, str, str)
		self.history_stamp = None
		self.refresh_source = None
		self.allbackup_tree.connect("map", self.start_refresh)
		self.allbackup_tree.connect("unmap", self.stop_refresh)
		self.allbackup_tree.set_model(self.model)
		self.allbackup_tree.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
		self.allbackup_tree.get_selection().connect("changed", self.on_appbackup_selected)
		
		# backup packages list treeview
		self.treeview_backup_list = self.builder.get_object("treeview_backup_list")
		self.builder.get_object("button_select").connect("clicked", self.set_selection, self.treeview_backup_list, True, False)
		self.builder.get_object("button_deselect").connect("clicked", self.set_selection, self.treeview_backup_list, False, False)
		tog = Gtk.CellRendererToggle()
		tog.connect("toggled", self.toggled_cb, self.treeview_backup_list)
		c1 = Gtk.TreeViewColumn("", tog, active=0)
		c1.set_cell_data_func(tog, self.celldatamethod_checkbox)
		self.treeview_backup_list.append_column(c1)
		c2 = Gtk.TreeViewColumn("", Gtk.CellRendererText(), markup=2)
		self.treeview_backup_list.append_column(c2)
		
		# File chooser to select existing apps list
		file_filter = Gtk.FileFilter()
		file_filter.add_pattern ("*.list")
		self.restore_filechooser = self.builder.get_object("filechooserbutton_package_source")
		self.restore_filechooser.connect("file-set", self.restore_pkg_validate_file)
		self.restore_filechooser.set_filter(file_filter)
		
		# choose a package list
		self.treeview_restore_list = self.builder.get_object("treeview_restore_list")
		self.builder.get_object("button_select_list").connect("clicked", self.set_selection, self.treeview_restore_list, True, True)
		self.builder.get_object("button_deselect_list").connect("clicked", self.set_selection, self.treeview_restore_list, False, True)
		self.builder.get_object("button_refresh").connect("clicked", self.restore_pkg_load_from_file)
		tog = Gtk.CellRendererToggle()
		tog.connect("toggled", self.toggled_cb, self.treeview_restore_list)
		c1 = Gtk.TreeViewColumn("", tog, active=0, activatable=2)
		c1.set_cell_data_func(tog, self.celldatamethod_checkbox)
		self.treeview_restore_list.append_column(c1)
		c2 = Gtk.TreeViewColumn("", Gtk.CellRendererText(), markup=1)
		self.treeview_restore_list.append_column(c2)

		self.name_entry = builder.get_object("appbackup_name")
		self.editor = ScheduleEditor()
		builder.get_object("schedule_slot").add(self.editor.widget)
		self.schedule_toggle = self.editor.enabled
		self.status_label = self.editor.get("status")
		self.disable = self.editor.get("disable")
		self.schedule_toggle.connect("notify::active", self.update_schedule_mode)
		self.editor.get("refresh").connect("clicked", self.refresh_status)
		self.disable.connect("clicked", self.disable_schedule)

	def refresh_status(self, widget=None):
		try:
			status = self.schedule.status()
			self.status_label.set_text("\n".join(describe_status(status)))
			self.disable.set_sensitive(status["enabled"] or bool(status["next_run"]))
		except (OSError, ValueError, RuntimeError) as error:
			self.status_label.set_text(_("Could not load the APT backup schedule: %s") % error)
			self.disable.set_sensitive(False)

	def disable_schedule(self, widget):
		try:
			self.schedule.disable()
			self.refresh_status()
		except (OSError, ValueError, RuntimeError) as error:
			show_message(self.window, _("APT backup schedule failed: %s") % error, Gtk.MessageType.ERROR)

	def update_schedule_mode(self, toggle, param=None):
		active = toggle.get_active()
		self.button_forward.set_visible(not active)
		self.button_apply.set_visible(active)
		self.button_apply.set_sensitive(True)
		if active:
			self.refresh_status()

	def show_destination(self, editing=False):
		self.editing_schedule = editing
		self.stack.set_visible_child_name("appbackup_page2")
		self.button_back.set_sensitive(True)
		self.button_back.show()
		self.button_forward.set_sensitive(True)
		self.schedule_toggle.set_sensitive(not editing)
		try:
			settings = (self.schedule.settings() or {}) if editing else {}
		except (OSError, ValueError) as error:
			show_message(self.window, _("Could not load the APT backup schedule: %s") % error, Gtk.MessageType.ERROR)
			settings = {}
		self.name_entry.set_text(settings.get("name", ""))
		self.editor.load(settings)
		if editing:
			self.destination.unselect_all()
			if settings:
				self.destination.set_filename(settings["destination"])
		if self.schedule_toggle.get_active() == editing:
			self.update_schedule_mode(self.schedule_toggle)
		else:
			self.schedule_toggle.set_active(editing)

	def back_callback(self, widget):
		if not self.stack.get_visible():
			return
		# Back button
		page = self.stack.get_visible_child_name()
		module_logger.debug("Previous page: %s", page)
		if page in ("appbackup_page1", "apprestore_page1") or (page == "appbackup_page2" and self.editing_schedule):
			# Show App backup main page
			self.load_mainpage()
		elif page == "appbackup_page2":
			self.button_apply.hide()
			# show manually installed packages list page
			self.stack.set_visible_child_name("appbackup_page1")
			self.show_apps_list()
			self.button_back.show()
			self.button_forward.show()
		elif page == "apprestore_page2":
			self.stack.set_visible_child_name("apprestore_page1")
			self.button_back.set_sensitive(True)
			self.button_back.show()
			self.button_forward.show()
			self.button_apply.hide()
		elif page == "apprestore_page3":
			self.stack.set_visible_child_name("apprestore_page2")
			self.button_back.set_sensitive(True)
			self.button_back.show()
			self.button_forward.show()
			self.button_apply.hide()
		
		curr_page = self.stack.get_visible_child_name()
		module_logger.debug("Showing appbackup page: %s on back button", curr_page)
	
	def forward_callback(self, widget):
		if not self.stack.get_visible():
			return
		# Go forward
		page = self.stack.get_visible_child_name()
		module_logger.debug("Previous page: %s", page)
		self.button_back.set_sensitive(True)
		if page == "appbackup_page1":
			self.show_destination()
		elif page == "appbackup_page2":
			self.backup_dest = self.destination.get_filename()
			if not self.backup_dest:
				show_message(self.window, _("No backup destination is selected."))
				return
			if self.schedule_toggle.get_active():
				try:
					self.schedule.configure(destination=self.backup_dest, name=self.name_entry.get_text().strip(),
					                        **self.editor.values())
				except (OSError, ValueError, RuntimeError) as error:
					show_message(self.window, _("APT backup schedule failed: %s") % error, Gtk.MessageType.ERROR)
					return
			else:
				name = self.name_entry.get_text()
				self.backup_manager.pkg_backup_save_to_file(name, self.backup_dest, self.cache)
			self.load_mainpage()
		elif page == "apprestore_page1":
			self.stack.set_visible_child_name("apprestore_page2")
			self.button_back.show()
			self.button_forward.hide()
			self.button_apply.show()
			self.restore_pkg_load_from_file(widget)
		elif page == "apprestore_page2":
			inst = False
			model = self.treeview_restore_list.get_model()
			if len(model) == 0:
				show_message(self.window, _("No packages need to be installed."))
				return
			for row in model:
				if row[0]:
					inst = True
					break
			if not inst:
				show_message(self.window, _("No packages selected to install."))
				return
			else:
				self.restore_pkg_install_packages()
			if inst:
				self.stack.set_visible_child_name("apprestore_page3")
				self.button_back.show()
				self.button_apply.hide()
				self.button_forward.show()
		elif page == "apprestore_page3":
			self.stack.set_visible_child_name("appbackup_main")
			self.button_back.set_sensitive(False)
			self.button_back.hide()
			self.button_forward.hide()
			self.load_mainpage()
		
		page = self.stack.get_visible_child_name()
		module_logger.debug("Showing appbackup page: %s on forward button", page)
	
	def toggled_cb(self, ren, path, treeview):
		model = treeview.get_model()
		iter = model.get_iter(path)
		if iter != None:
			checked = model.get_value(iter, 0)
			model.set_value(iter, 0, (not checked))
	
	def celldatamethod_checkbox(self, column, cell, model, iter, app_list):
		checked = model.get_value(iter, 0)
		cell.set_property("active", checked)
	
	def set_selection(self, w, treeview, selection, check):
		# Select / deselect all
		model = treeview.get_model()
		for row in model:
			if check:
				if row[2]:
					row[0] = selection
			else:
				row[0] = selection
	
	def show_apps_list(self):
		# Update apt cache
		apt_pkg.init()
		self.cache = apt_pkg.Cache()					# all cache packages
		module_logger.debug(_("Showing manually installed apps list..."))
		model = Gtk.ListStore(bool, str, str)
		model.set_sort_column_id(1, Gtk.SortType.ASCENDING)
		
		try:
			installed_pkg_list = self.backup_manager.create_installed_pkg_list(self.cache)
			for item in installed_pkg_list:
				model.append(item)
			self.treeview_backup_list.set_model(model)
			self.stack.set_visible_child_name("appbackup_page1")
			self.button_back.set_sensitive(True)
			self.button_back.show()
			self.button_forward.show()
		except Exception as e:
			print(e)
			show_message(self.window, _("Could not get manually installed packages. Check logs for more details."))
			self.stack.set_visible_child_name("appbackup_main")
			self.button_back.hide()
			self.button_forward.hide()
			self.load_mainpage()
	
	def restore_pkg_validate_file(self, filechooser):
		self.backup_src = filechooser.get_filename()
		# Check the file validity
		try:
			self.backup_manager.read_package_list(self.backup_src)
		except ValueError as detail:
			show_message(self.window, _("The selected file is not a valid software selection."))
			self.button_forward.set_sensitive(False)
			module_logger.debug(detail)
		except (OSError, TypeError) as detail:
			show_message(self.window, _("An error occurred while reading the file."))
			self.button_forward.set_sensitive(False)
			module_logger.debug(detail)
		else:
			module_logger.debug(_("Validation passed for restore file: %s") % self.backup_src)
			self.button_forward.set_sensitive(True)

	def restore_pkg_load_from_file(self, widget=None):
		# Load package list into treeview
		apt_pkg.init()
		self.cache = apt_pkg.Cache()					# all cache packages
		self.button_forward.hide()
		self.button_apply.show()
		self.button_apply.set_sensitive(True)
		model = Gtk.ListStore(bool, str, bool, str)
		self.treeview_restore_list.set_model(model)
		try:
			names = self.backup_manager.read_package_list(self.backup_src)
			package_records = apt_pkg.PackageRecords(self.cache)
			for name, candidate in self.backup_manager.restore_candidates(self.cache, names):
				if candidate is None:
					status = "%s\n<small>%s</small>" % (name, _("Could not locate the package."))
					model.append([False, status, False, name])
					continue
				status = name
				description = candidate.translated_description
				if description and description.file_list:
					package_records.lookup(description.file_list[0])
					status = "%s\n<small>%s</small>" % (
						name, GLib.markup_escape_text(package_records.short_desc)
					)
				model.append([True, status, True, name])
		except Exception as detail:
			show_message(self.window, _("An error occurred while reading the file."))
			module_logger.debug(detail)
		if len(model) == 0:
			self.stack.set_visible_child_name("apprestore_page3")
			self.button_forward.show()
			self.button_back.hide()
			self.button_apply.hide()
		else:
			self.button_back.show()
			self.stack.set_visible_child_name("apprestore_page2")
	
	def apt_run_transaction(self, transaction):
		transaction.connect("finished", self.on_transaction_finish)
		dia = AptProgressDialog(transaction, parent=self.window)
		dia.run(close_on_finished=True, show_error=True, reply_handler=lambda: True, error_handler=self.apt_on_error)
	
	def apt_simulate_trans(self, trans):
		trans.simulate(reply_handler=lambda: self.apt_confirm_deps(trans), error_handler=self.apt_on_error)
	
	def apt_confirm_deps(self, trans):
		try:
			if [pkgs for pkgs in trans.dependencies if pkgs]:
				dia = AptConfirmDialog(trans, parent=self.window)
				res = dia.run()
				dia.hide()
				if res != Gtk.ResponseType.OK:
					return
			self.apt_run_transaction(trans)
		except Exception as e:
			print(e)
	
	def apt_on_error(self, error):
		if isinstance(error, aptdaemon.errors.NotAuthorizedError):
			# Silently ignore auth failures
			return
		elif not isinstance(error, aptdaemon.errors.TransactionFailed):
			# Catch internal errors of the client
			error = aptdaemon.errors.TransactionFailed(ERROR_UNKNOWN, str(error))
		dia = AptErrorDialog(error)
		dia.run()
		dia.hide()
	
	def on_transaction_finish(self, transaction, exit_state):
		# Refresh
		self.restore_pkg_load_from_file()
	
	def restore_pkg_install_packages(self):
		packages = []
		model = self.treeview_restore_list.get_model()
		for row in model:
			if row[0]:
				packages.append(row[3])
		ac = aptdaemon.client.AptClient()
		ac.install_packages(packages, reply_handler=self.apt_simulate_trans, error_handler=self.apt_on_error)
	
	# Stack pages load functions
	def load_mainpage(self):
		module_logger.debug(_("Loading main page with available backups lists."))
		self.app_db_list = self.backup_manager.back_compat()
		self.stack.set_visible_child_name("appbackup_main")
		self.button_back.set_sensitive(False)
		self.button_back.hide()
		self.button_forward.hide()
		self.button_apply.hide()
		self.refresh_tree(force=True)

	def start_refresh(self, tree):
		if self.refresh_source is None:
			self.refresh_source = GLib.timeout_add_seconds(3, self.refresh_tree)

	def stop_refresh(self, tree):
		if self.refresh_source is not None:
			GLib.source_remove(self.refresh_source)
			self.refresh_source = None

	def refresh_tree(self, force=False):
		try:
			settings = self.schedule.settings()
			files = [self.schedule.history, self.schedule.timer]
			if settings:
				files.append(Path(settings["destination"]))
			stamp = [path.stat().st_mtime_ns if path.exists() else None for path in files]
			if not force and stamp == self.history_stamp:
				return True
			records = self.schedule.visible_records(settings)
			self.history_stamp = stamp
		except (OSError, ValueError, KeyError) as error:
			module_logger.warning("Cannot load APT history: %s", error)
			if not force:
				return True
			settings, records = None, []

		tree = self.allbackup_tree
		selected = [row[COL_ID] for row in self.selected_rows()]
		expanded = self.history_expanded()
		self.model.clear()
		self.on_appbackup_selected(tree.get_selection())
		rows = {}
		if settings or records:
			created = (settings or {}).get("created")
			date = datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M") if created else "—"
			location = settings["destination"] if settings else ""
			parent = self.model.append(None, [PROFILE_ID, (settings or {}).get("name") or PROFILE_ID, date,
			                                policy_text(settings) if settings else "—", location, "profile", ""])
			rows[PROFILE_ID] = parent
			for record in records:
				path = Path(record["path"])
				date = datetime.fromtimestamp(record["time"]).strftime("%Y-%m-%d %H:%M")
				rows[str(path)] = self.model.append(parent, [str(path), path.name, date, record["tags"],
				                                            str(path.parent), "scheduled", str(path)])
			if expanded:
				tree.expand_row(self.model.get_path(parent), False)
		for backup in self.app_db_list:
			path = os.path.join(backup["location"], backup["filename"])
			rows[backup["uuid"]] = self.model.append(None, [backup["uuid"], backup["name"], backup["created"],
			                                               _("Manual"), backup["location"], "manual", path])
		for identifier in selected:
			if identifier in rows:
				tree.get_selection().select_iter(rows[identifier])
		return True

	def history_expanded(self):
		for row in self.model:
			if row[COL_KIND] == "profile" and self.model.iter_has_child(row.iter):
				return self.allbackup_tree.row_expanded(row.path)
		return True

	def selected_rows(self):
		model, paths = self.allbackup_tree.get_selection().get_selected_rows()
		return [tuple(model[path]) for path in paths]

	def on_appbackup_selected(self, selection):
		rows = self.selected_rows()
		self.add_button.set_sensitive(len(rows) <= 1)
		self.restore_button.set_sensitive(len(rows) <= 1)
		self.edit_button.set_sensitive(len(rows) == 1 and rows[0][COL_KIND] == "profile")
		self.browse_button.set_sensitive(any(row[COL_LOCATION] for row in rows))
		self.remove_button.set_sensitive(any(row[COL_PATH] for row in rows))

	def reload_nav_btns(self, button_back, button_forward, button_apply, app_backup=False):
		module_logger.debug(_("Reloading navigation buttons for app backup."))
		# nav buttons
		self.button_back = button_back
		self.button_forward = button_forward
		self.button_apply = button_apply
		
		if app_backup and not getattr(self, "nav_connected", False):
			self.nav_connected = True
			self.button_back.connect("clicked", self.back_callback)
			self.button_forward.connect("clicked", self.forward_callback)
			self.button_apply.connect("clicked", self.forward_callback)
	
	# Main button definitions
	def on_backup_apps(self, widget):
		# On add button press
		module_logger.debug(_("Starting app backup list process"))
		# show manually installed packages list page
		self.show_apps_list()
	
	def on_restore_apps(self, widget):
		# On restore button press
		module_logger.debug(_("Starting app restore list process"))
		self.stack.set_visible_child_name("apprestore_page1")
		self.button_back.set_sensitive(True)
		self.button_forward.set_sensitive(False)
		rows = self.selected_rows()
		self.restore_filechooser.unselect_all()
		if len(rows) == 1 and rows[0][COL_PATH]:
			path = rows[0][COL_PATH]
			if self.restore_filechooser.set_filename(path):
				self.restore_pkg_validate_file(self.restore_filechooser)
		self.button_back.show()
		self.button_forward.show()
		self.button_apply.hide()

	def on_edit_appbackup(self, widget):
		self.show_destination(editing=True)

	def on_browse_appbackup(self, widget):
		for location in dict.fromkeys(row[COL_LOCATION] for row in self.selected_rows()):
			if location:
				subprocess.Popen(["xdg-open", location])

	def on_remove_appbackup(self, widget):
		files = [row for row in self.selected_rows() if row[COL_PATH]]
		paths = "\n".join(row[COL_PATH] for row in files)
		if not files or not delete_confirm(self.window, _("app backup"), paths):
			return
		errors = []
		for row in files:
			path = row[COL_PATH]
			try:
				if row[COL_KIND] == "scheduled":
					self.schedule.remove(path)
				else:
					os.remove(path)
					self.db_manager.write_db([item for item in self.db_manager.read_db() if item["uuid"] != row[COL_ID]])
			except (OSError, ValueError) as error:
				errors.append(f"{path}: {error}")
		if errors:
			show_message(self.window, _("Could not remove backup: %s") % "\n".join(errors), Gtk.MessageType.ERROR)
		self.load_mainpage()
