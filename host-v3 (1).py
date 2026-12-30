#!/usr/bin/env python3
"""
Telegram Python Hosting Bot - Complete Single File Solution
Updated: Added Approve/Reject file workflow, Broadcast command, and fixed bugs.
"""

import os
import sys
import json
import sqlite3
import subprocess
import signal
import time
import shutil
import zipfile
import tempfile
import logging
import asyncio
import psutil
import requests
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, asdict
from contextlib import contextmanager

# Telegram imports
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
    ConversationHandler,
)

# ==================================================
# CONFIGURATION
# ==================================================

# Bot Configuration
BOT_TOKEN = "9270103226:AAGAR32Lc5C229sJE_A6usGXL2ENk_A0100"
OWNER_ID = 8873533621  # Your Telegram User ID
OWNER_USERNAME = "@anandabbu"
UPDATES_CHANNEL = "https://t.me/kengdestroyer"
# Update this with your actual channel username/link

# Hosting Configuration
HOSTING_BASE_DIR = "hosting_data"
MAX_FILE_SIZE_MB = 50
MAX_FILES_PER_USER = 20
MAX_PROCESSES_PER_USER = 5
MAX_LOG_SIZE_MB = 10
AUTO_RESTART_CRASHED = True
CHECK_INTERVAL_SECONDS = 30

# Database
DB_FILE = "hosting_bot.db"

# ==================================================
# LOGGING
# ==================================================

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ==================================================
# DATABASE LAYER
# ==================================================

class Database:
    def __init__(self, db_file: str):
        self.db_file = db_file
        self.init_db()

    @contextmanager
    def get_connection(self):
        conn = sqlite3.connect(self.db_file)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def init_db(self):
        with self.get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    last_name TEXT,
                    created_at TEXT,
                    is_admin INTEGER DEFAULT 0,
                    file_count INTEGER DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    filename TEXT,
                    file_path TEXT,
                    log_path TEXT,
                    pid INTEGER,
                    status TEXT,
                    approval_status TEXT DEFAULT 'pending',
                    start_time TEXT,
                    created_at TEXT,
                    restart_count INTEGER DEFAULT 0,
                    auto_restart INTEGER DEFAULT 1,
                    process_type TEXT DEFAULT 'python',
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
            """)
            # Migration for existing DBs without approval_status
            try:
                conn.execute("ALTER TABLE projects ADD COLUMN approval_status TEXT DEFAULT 'pending'")
            except sqlite3.OperationalError:
                pass

            conn.execute("""
                CREATE TABLE IF NOT EXISTS commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER,
                    command TEXT,
                    executed_at TEXT,
                    output TEXT,
                    FOREIGN KEY (project_id) REFERENCES projects(id)
                )
            """)
            
            # Add admin user
            conn.execute("""
                INSERT OR REPLACE INTO users (user_id, username, is_admin, created_at)
                VALUES (?, ?, 1, ?)
            """, (OWNER_ID, OWNER_USERNAME, datetime.now().isoformat()))
            conn.commit()

    def add_user(self, user_id: int, username: str, first_name: str, last_name: str = ""):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO users (user_id, username, first_name, last_name, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (user_id, username, first_name, last_name, datetime.now().isoformat()))
            conn.commit()

    def get_user(self, user_id: int):
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()

    def get_all_users(self):
        with self.get_connection() as conn:
            return conn.execute("SELECT * FROM users").fetchall()

    def add_project(self, user_id: int, filename: str, file_path: str, log_path: str, 
                   pid: int = 0, status: str = "pending", approval_status: str = "pending"):
        with self.get_connection() as conn:
            cursor = conn.execute("""
                INSERT INTO projects (user_id, filename, file_path, log_path, pid, status, approval_status, start_time, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (user_id, filename, file_path, log_path, pid, status, approval_status,
                  datetime.now().isoformat(), datetime.now().isoformat()))
            project_id = cursor.lastrowid
            conn.commit()
            return project_id

    def get_project(self, project_id: int):
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()

    def get_user_projects(self, user_id: int):
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM projects WHERE user_id = ? ORDER BY created_at DESC", 
                (user_id,)
            ).fetchall()

    def get_all_projects(self):
        with self.get_connection() as conn:
            return conn.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()

    def get_pending_projects(self):
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM projects WHERE approval_status = 'pending' ORDER BY created_at DESC"
            ).fetchall()

    def update_approval_status(self, project_id: int, approval_status: str):
        with self.get_connection() as conn:
            conn.execute("""
                UPDATE projects SET approval_status = ?
                WHERE id = ?
            """, (approval_status, project_id))
            conn.commit()

    def update_project_status(self, project_id: int, status: str, pid: int = None):
        with self.get_connection() as conn:
            if pid is not None:
                conn.execute("""
                    UPDATE projects SET status = ?, pid = ?, start_time = ?
                    WHERE id = ?
                """, (status, pid, datetime.now().isoformat(), project_id))
            else:
                conn.execute("""
                    UPDATE projects SET status = ?
                    WHERE id = ?
                """, (status, project_id))
            conn.commit()

    def update_project_pid(self, project_id: int, pid: int):
        with self.get_connection() as conn:
            conn.execute("""
                UPDATE projects SET pid = ?
                WHERE id = ?
            """, (pid, project_id))
            conn.commit()

    def increment_restart_count(self, project_id: int):
        with self.get_connection() as conn:
            conn.execute("""
                UPDATE projects SET restart_count = restart_count + 1
                WHERE id = ?
            """, (project_id,))
            conn.commit()

    def delete_project(self, project_id: int):
        with self.get_connection() as conn:
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            conn.commit()

    def get_running_projects(self):
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM projects WHERE status = 'running'"
            ).fetchall()

    def get_stats(self):
        with self.get_connection() as conn:
            total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            total_files = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            running = conn.execute("SELECT COUNT(*) FROM projects WHERE status = 'running'").fetchone()[0]
            stopped = conn.execute("SELECT COUNT(*) FROM projects WHERE status = 'stopped'").fetchone()[0]
            crashed = conn.execute("SELECT COUNT(*) FROM projects WHERE status = 'crashed'").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM projects WHERE approval_status = 'pending'").fetchone()[0]
            return {
                "total_users": total_users,
                "total_files": total_files,
                "running": running,
                "stopped": stopped,
                "crashed": crashed,
                "pending": pending
            }

# ==================================================
# PROCESS MANAGER
# ==================================================

class ProcessManager:
    def __init__(self, db: Database):
        self.db = db
        self.processes = {}  # pid -> subprocess.Popen
        self.running_projects = set()
        self.monitoring_task = None

    def start_process(self, project_id: int, file_path: str, log_path: str) -> Tuple[bool, int, str]:
        """Start a Python process and return (success, pid, error_message)"""
        try:
            # Check if file exists
            if not os.path.exists(file_path):
                return False, 0, "File not found"

            # Open log file
            log_file = open(log_path, 'a')
            
            # Start process
            process = subprocess.Popen(
                [sys.executable, file_path],
                stdout=log_file,
                stderr=log_file,
                stdin=subprocess.PIPE,
                text=True,
                preexec_fn=os.setsid if os.name != 'nt' else None
            )
            
            pid = process.pid
            self.processes[pid] = process
            self.running_projects.add(project_id)
            
            # Update database
            self.db.update_project_status(project_id, "running", pid)
            
            logger.info(f"Started process {pid} for project {project_id}")
            return True, pid, ""
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Failed to start process: {error_msg}")
            return False, 0, error_msg

    def stop_process(self, project_id: int, pid: int) -> Tuple[bool, str]:
        """Stop a process and return (success, message)"""
        try:
            if pid == 0:
                return False, "No PID found"
                
            # Check if process exists
            if not self.is_process_running(pid):
                return False, "Process not running"
            
            # Terminate process
            process = self.processes.get(pid)
            if process:
                if os.name != 'nt':
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                else:
                    process.terminate()
                
                # Wait for process to terminate
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name != 'nt':
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                    else:
                        process.kill()
                    process.wait()
            else:
                # Process not in our tracking, use system kill
                if os.name != 'nt':
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                else:
                    subprocess.run(['taskkill', '/F', '/PID', str(pid)], capture_output=True)
            
            # Cleanup
            if pid in self.processes:
                del self.processes[pid]
            self.running_projects.discard(project_id)
            
            # Update database
            self.db.update_project_status(project_id, "stopped")
            
            logger.info(f"Stopped process {pid} for project {project_id}")
            return True, "Process stopped successfully"
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Failed to stop process: {error_msg}")
            return False, error_msg

    def restart_process(self, project_id: int, file_path: str, log_path: str) -> Tuple[bool, int, str]:
        """Restart a process and return (success, new_pid, message)"""
        # Get current process info
        project = self.db.get_project(project_id)
        if not project:
            return False, 0, "Project not found"
        
        # Stop existing process
        if project['pid'] > 0:
            success, msg = self.stop_process(project_id, project['pid'])
            if not success and "not running" not in msg:
                return False, 0, f"Failed to stop: {msg}"
        
        # Increment restart count
        self.db.increment_restart_count(project_id)
        
        # Start new process
        success, pid, error = self.start_process(project_id, file_path, log_path)
        if not success:
            return False, 0, f"Failed to start: {error}"
        
        return True, pid, "Process restarted successfully"

    def is_process_running(self, pid: int) -> bool:
        """Check if a process with given PID is running"""
        try:
            if os.name != 'nt':
                # Unix: check if process exists
                os.kill(pid, 0)
                return True
            else:
                # Windows: use psutil
                return psutil.pid_exists(pid)
        except (OSError, ProcessLookupError):
            return False

    def send_stdin(self, pid: int, command: str) -> Tuple[bool, str]:
        """Send input to process's stdin"""
        try:
            process = self.processes.get(pid)
            if not process:
                return False, "Process not found in tracking"
            
            if not process.stdin:
                return False, "Process does not support stdin"
            
            process.stdin.write(command + '\n')
            process.stdin.flush()
            return True, "Command sent successfully"
            
        except Exception as e:
            return False, f"Failed to send command: {str(e)}"

    async def check_all_processes(self):
        """Check all running processes and update status if crashed"""
        running_projects = self.db.get_running_projects()
        
        for project in running_projects:
            pid = project['pid']
            project_id = project['id']
            
            if pid == 0:
                self.db.update_project_status(project_id, "stopped")
                continue
                
            if not self.is_process_running(pid):
                # Process crashed
                self.db.update_project_status(project_id, "crashed")
                self.running_projects.discard(project_id)
                if pid in self.processes:
                    del self.processes[pid]
                
                logger.warning(f"Process {pid} for project {project_id} crashed")
                
                # Auto-restart if enabled
                if AUTO_RESTART_CRASHED and project['auto_restart'] and project['approval_status'] == 'approved':
                    logger.info(f"Auto-restarting project {project_id}")
                    file_path = project['file_path']
                    log_path = project['log_path']
                    success, new_pid, _ = self.start_process(project_id, file_path, log_path)
                    if success:
                        logger.info(f"Auto-restarted project {project_id} with PID {new_pid}")
        
        # Clean up dead processes from tracking
        for pid in list(self.processes.keys()):
            if not self.is_process_running(pid):
                del self.processes[pid]

    async def monitor_loop(self):
        """Background monitoring loop"""
        while True:
            try:
                await self.check_all_processes()
            except Exception as e:
                logger.error(f"Monitoring error: {e}")
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

# ==================================================
# FILE MANAGER
# ==================================================

class FileManager:
    def __init__(self, base_dir: str, db: Database, process_manager: ProcessManager):
        self.base_dir = Path(base_dir)
        self.db = db
        self.process_manager = process_manager
        self.base_dir.mkdir(exist_ok=True)

    def get_user_dir(self, user_id: int) -> Path:
        """Get user's directory, create if not exists"""
        user_dir = self.base_dir / str(user_id)
        user_dir.mkdir(exist_ok=True)
        return user_dir

    def save_file(self, user_id: int, filename: str, content: bytes) -> Tuple[bool, str, str]:
        """Save uploaded file, returns (success, file_path, error_message)"""
        try:
            # Validate filename
            if not filename.endswith('.py') and not filename.endswith('.zip'):
                return False, "", "Only .py and .zip files are allowed"
            
            # Check file size
            if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
                return False, "", f"File size exceeds {MAX_FILE_SIZE_MB}MB limit"
            
            # Check user file count
            user_projects = self.db.get_user_projects(user_id)
            if len(user_projects) >= MAX_FILES_PER_USER:
                return False, "", f"Maximum {MAX_FILES_PER_USER} files per user"
            
            # Check running processes
            running_count = sum(1 for p in user_projects if p['status'] == 'running')
            if running_count >= MAX_PROCESSES_PER_USER:
                return False, "", f"Maximum {MAX_PROCESSES_PER_USER} processes per user"
            
            user_dir = self.get_user_dir(user_id)
            file_path = user_dir / filename
            
            # Check if file already exists
            if file_path.exists():
                # For safety, rename old file
                backup_path = user_dir / f"{filename}.old"
                if backup_path.exists():
                    backup_path.unlink()
                file_path.rename(backup_path)
            
            # Save file
            with open(file_path, 'wb') as f:
                f.write(content)
            
            return True, str(file_path), ""
            
        except Exception as e:
            return False, "", str(e)

    def delete_file(self, project_id: int, user_id: int, is_admin: bool = False) -> Tuple[bool, str]:
        """Delete project file and its logs"""
        try:
            project = self.db.get_project(project_id)
            if not project:
                return False, "Project not found"
            
            # Verify ownership
            if project['user_id'] != user_id and not is_admin:
                return False, "Access denied"
            
            # Stop process if running
            if project['pid'] > 0 and project['status'] == 'running':
                self.process_manager.stop_process(project_id, project['pid'])
            
            # Delete files
            file_path = Path(project['file_path'])
            if file_path.exists():
                file_path.unlink()
            
            # Delete log file
            log_path = Path(project['log_path'])
            if log_path.exists():
                log_path.unlink()
            
            # Delete from database
            self.db.delete_project(project_id)
            
            return True, "Project deleted successfully"
            
        except Exception as e:
            return False, str(e)

    def get_log_content(self, project_id: int, max_lines: int = 100) -> Tuple[bool, str]:
        """Get log file content"""
        try:
            project = self.db.get_project(project_id)
            if not project:
                return False, "Project not found"
            
            log_path = Path(project['log_path'])
            if not log_path.exists():
                return False, "Log file not found"
            
            # Check log size
            log_size = log_path.stat().st_size
            if log_size > MAX_LOG_SIZE_MB * 1024 * 1024:
                return False, f"Log file too large ({log_size / (1024*1024):.1f}MB)"
            
            with open(log_path, 'r', encoding='utf-8', errors='ignore') as f:
                lines = f.readlines()
                
            if len(lines) > max_lines:
                lines = lines[-max_lines:]
                content = f"... (showing last {max_lines} lines)\n\n"
            else:
                content = ""
            
            content += ''.join(lines)
            return True, content
            
        except Exception as e:
            return False, str(e)

    def extract_zip(self, user_id: int, zip_path: str) -> Tuple[bool, str, List[str]]:
        """Extract zip file and return success, message, list of Python files"""
        try:
            user_dir = self.get_user_dir(user_id)
            
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                zip_ref.extractall(user_dir)
            
            # Find Python files in extracted directory
            python_files = []
            for root, _, files in os.walk(user_dir):
                for file in files:
                    if file.endswith('.py') and 'site-packages' not in root:
                        rel_path = os.path.relpath(os.path.join(root, file), user_dir)
                        python_files.append(rel_path)
            
            return True, f"Extracted {len(python_files)} Python files", python_files
            
        except Exception as e:
            return False, str(e), []

    def install_requirements(self, user_id: int) -> Tuple[bool, str]:
        """Install requirements.txt if exists"""
        try:
            user_dir = self.get_user_dir(user_id)
            req_file = user_dir / 'requirements.txt'
            
            if not req_file.exists():
                return True, "No requirements.txt found"
            
            result = subprocess.run(
                [sys.executable, '-m', 'pip', 'install', '-r', str(req_file)],
                capture_output=True,
                text=True,
                timeout=300
            )
            
            if result.returncode == 0:
                return True, "Dependencies installed successfully"
            else:
                return False, f"Installation failed: {result.stderr}"
                
        except subprocess.TimeoutExpired:
            return False, "Installation timed out"
        except Exception as e:
            return False, str(e)

# ==================================================
# TELEGRAM BOT HANDLERS
# ==================================================

class HostingBot:
    def __init__(self, token: str):
        self.token = token
        self.db = Database(DB_FILE)
        self.process_manager = ProcessManager(self.db)
        self.file_manager = FileManager(HOSTING_BASE_DIR, self.db, self.process_manager)
        self.start_time = datetime.now()
        self.monitor_task = None
        
        # Initialize bot
        self.application = None
        self.setup_bot()

    def setup_bot(self):
        """Setup the bot application"""
        self.application = Application.builder().token(self.token).build()
        self.setup_handlers()

    def setup_handlers(self):
        """Setup all handlers"""
        # Command handlers
        self.application.add_handler(CommandHandler("start", self.start_command))
        self.application.add_handler(CommandHandler("admin", self.admin_command))
        self.application.add_handler(CommandHandler("approve", self.approve_command))
        self.application.add_handler(CommandHandler("reject", self.reject_command))
        self.application.add_handler(CommandHandler("broadcast", self.broadcast_command))
        
        # Callback handlers
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^main$"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^(upload|files|stats|speed|command|updates|contact|admin_panel|admin_projects|admin_stats|admin_refresh|admin_pending|admin_broadcast)$"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^file_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^project_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^approve_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^reject_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^action_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^confirm_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^back_to_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^run_py_"))
        self.application.add_handler(CallbackQueryHandler(self.button_callback, pattern="^command_"))
        
        # Message handlers
        self.application.add_handler(MessageHandler(filters.Document.ALL, self.handle_file_upload))
        self.application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_command_input))

    async def start_monitoring(self):
        """Start the background monitoring task after event loop is running"""
        if self.monitor_task is None or self.monitor_task.done():
            self.monitor_task = asyncio.create_task(self.process_manager.monitor_loop())
            logger.info("Monitoring task started")

    async def start_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /start command"""
        user = update.effective_user
        self.db.add_user(user.id, user.username or "", user.first_name or "", user.last_name or "")
        
        await self.show_main_menu(update, context)

    async def admin_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /admin command"""
        user_id = update.effective_user.id
        if user_id != OWNER_ID:
            await update.message.reply_text("⚠️ Admin access required.")
            return
        
        await self.show_admin_panel(update, context)

    async def approve_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /approve <project_id> command"""
        user_id = update.effective_user.id
        if user_id != OWNER_ID:
            await update.message.reply_text("⚠️ Admin access required.")
            return

        if not context.args:
            await update.message.reply_text("Usage: /approve <project_id>")
            return

        try:
            project_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("❌ Invalid project ID.")
            return

        await self._approve_project(project_id, context, update=update)

    async def reject_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /reject <project_id> [reason] command"""
        user_id = update.effective_user.id
        if user_id != OWNER_ID:
            await update.message.reply_text("⚠️ Admin access required.")
            return

        if not context.args:
            await update.message.reply_text("Usage: /reject <project_id> [reason]")
            return

        try:
            project_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("❌ Invalid project ID.")
            return

        reason = " ".join(context.args[1:]) if len(context.args) > 1 else "Rejected by owner."
        await self._reject_project(project_id, reason, context, update=update)

    async def broadcast_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /broadcast <message> command to message all bot users"""
        user_id = update.effective_user.id
        if user_id != OWNER_ID:
            await update.message.reply_text("⚠️ Admin access required.")
            return

        if context.args:
            broadcast_text = " ".join(context.args)
            await self._send_broadcast(broadcast_text, update, context)
        else:
            context.user_data['waiting_for_broadcast'] = True
            await update.message.reply_text(
                "📢 Broadcast Mode\n\n"
                "Ab jo bhi message aap bhejenge, wo sabhi bot users ko chala jayega.\n"
                "Cancel karne ke liye /start dabayein."
            )

    async def _send_broadcast(self, text: str, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Send a broadcast message to all registered users"""
        users = self.db.get_all_users()
        sent = 0
        failed = 0

        status_msg = await update.effective_message.reply_text(
            f"📤 Broadcasting to {len(users)} users..."
        )

        formatted_msg = f"📢 *Announcement*\n\n{text}"

        for user in users:
            target_id = user['user_id']
            try:
                await context.bot.send_message(
                    chat_id=target_id,
                    text=formatted_msg,
                    parse_mode='Markdown'
                )
                sent += 1
            except Exception as e:
                logger.warning(f"Broadcast failed for user {target_id}: {e}")
                failed += 1
            await asyncio.sleep(0.05)  # Rate-limit safety

        await status_msg.edit_text(
            f"✅ Broadcast Complete!\n\n"
            f"👥 Total Users: {len(users)}\n"
            f"✔️ Sent: {sent}\n"
            f"❌ Failed: {failed}"
        )

    async def _approve_project(self, project_id: int, context: ContextTypes.DEFAULT_TYPE, update: Update = None, query=None):
        """Approve a project, start it, and notify the user"""
        project = self.db.get_project(project_id)
        if not project:
            msg = "❌ Project not found."
            if query:
                await query.edit_message_text(msg)
            elif update:
                await update.message.reply_text(msg)
            return

        if project['approval_status'] == 'approved' and project['status'] == 'running':
            msg = f"ℹ️ {project['filename']} is already approved and running."
            if query:
                await query.edit_message_text(msg)
            elif update:
                await update.message.reply_text(msg)
            return

        self.db.update_approval_status(project_id, 'approved')

        # Install requirements if present
        user_dir = self.file_manager.get_user_dir(project['user_id'])
        req_file = user_dir / 'requirements.txt'
        if req_file.exists():
            self.file_manager.install_requirements(project['user_id'])

        success, pid, error = self.process_manager.start_process(
            project_id, project['file_path'], project['log_path']
        )

        if success:
            admin_msg = f"✅ Approved & Started: {project['filename']} (ID: {project_id}, PID: {pid})"
            user_msg = (
                f"✅ Your file *{project['filename']}* has been approved and started!\n\n"
                f"🆔 PID: {pid}"
            )
        else:
            self.db.update_project_status(project_id, "crashed")
            admin_msg = f"⚠️ Approved {project['filename']} (ID: {project_id}), but failed to start: {error}"
            user_msg = (
                f"⚠️ Your file *{project['filename']}* was approved, but failed to start:\n`{error}`"
            )

        if query:
            await query.edit_message_text(admin_msg)
        elif update:
            await update.message.reply_text(admin_msg)

        try:
            await context.bot.send_message(
                chat_id=project['user_id'],
                text=user_msg,
                parse_mode='Markdown'
            )
        except Exception as e:
            logger.error(f"Failed to notify user {project['user_id']}: {e}")

    async def _reject_project(self, project_id: int, reason: str, context: ContextTypes.DEFAULT_TYPE, update: Update = None, query=None):
        """Reject a project, delete its file, and notify the user"""
        project = self.db.get_project(project_id)
        if not project:
            msg = "❌ Project not found."
            if query:
                await query.edit_message_text(msg)
            elif update:
                await update.message.reply_text(msg)
            return

        target_user_id = project['user_id']
        filename = project['filename']

        self.db.update_approval_status(project_id, 'rejected')
        self.file_manager.delete_file(project_id, target_user_id, is_admin=True)

        admin_msg = f"❌ Rejected & Deleted: {filename} (ID: {project_id})\nReason: {reason}"
        if query:
            await query.edit_message_text(admin_msg)
        elif update:
            await update.message.reply_text(admin_msg)

        try:
            await context.bot.send_message(
                chat_id=target_user_id,
                text=(
                    f"❌ Your file *{filename}* has been rejected by the admin.\n"
                    f"Reason: {reason}"
                ),
                parse_mode='Markdown'
            )
        except Exception as e:
            logger.error(f"Failed to notify user {target_user_id}: {e}")

    async def _notify_owner_for_approval(self, project_id: int, user, filename: str, file_path: str, context: ContextTypes.DEFAULT_TYPE):
        """Send uploaded file to owner with Approve/Reject buttons"""
        caption = (
            f"🆕 *New File Pending Approval*\n\n"
            f"👤 User: {user.first_name} (@{user.username or 'N/A'})\n"
            f"🆔 User ID: `{user.id}`\n"
            f"📄 File: `{filename}`\n"
            f"🔢 Project ID: `{project_id}`\n\n"
            f"Use buttons below or:\n"
            f"`/approve {project_id}`\n"
            f"`/reject {project_id} <reason>`"
        )
        keyboard = [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"approve_{project_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"reject_{project_id}")
            ]
        ]
        try:
            with open(file_path, 'rb') as f:
                await context.bot.send_document(
                    chat_id=OWNER_ID,
                    document=f,
                    filename=filename,
                    caption=caption,
                    parse_mode='Markdown',
                    reply_markup=InlineKeyboardMarkup(keyboard)
                )
        except Exception as e:
            logger.error(f"Failed to send file to owner: {e}")
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=caption,
                parse_mode='Markdown',
                reply_markup=InlineKeyboardMarkup(keyboard)
            )

    async def show_main_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show main menu with buttons"""
        user_id = update.effective_user.id
        stats = self.db.get_stats()
        
        # Get user stats
        user_projects = self.db.get_user_projects(user_id)
        user_running = sum(1 for p in user_projects if p['status'] == 'running')
        
        welcome_text = (
            "🏠 Main Menu\n\n"
            "Welcome to Python Hosting Bot!\n"
            "Select an option below:\n\n"
            f"📊 Your Stats: {len(user_projects)} files, {user_running} running"
        )
        
        keyboard = [
            [
                InlineKeyboardButton("📢 Updates Channel", callback_data="updates"),
                InlineKeyboardButton("📤 Upload File", callback_data="upload")
            ],
            [
                InlineKeyboardButton("📁 Check Files", callback_data="files"),
                InlineKeyboardButton("⚡ Bot Speed", callback_data="speed")
            ],
            [
                InlineKeyboardButton("📊 Statistics", callback_data="stats"),
                InlineKeyboardButton("📤 Send Command", callback_data="command")
            ],
            [
                InlineKeyboardButton("📞 Contact Owner", callback_data="contact")
            ]
        ]
        
        # Add owner quick buttons directly on main menu
        if user_id == OWNER_ID:
            pending_count = stats.get('pending', 0)
            keyboard.append([
                InlineKeyboardButton(f"⏳ Approvals ({pending_count})", callback_data="admin_pending"),
                InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast")
            ])
            keyboard.append([
                InlineKeyboardButton("⚙️ Admin Panel", callback_data="admin_panel")
            ])
        
        reply_markup = InlineKeyboardMarkup(keyboard)
        
        if update.callback_query:
            await update.callback_query.edit_message_text(
                welcome_text,
                reply_markup=reply_markup
            )
        else:
            await update.message.reply_text(
                welcome_text,
                reply_markup=reply_markup
            )

    async def show_admin_panel(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show admin panel"""
        user_id = update.effective_user.id
        if user_id != OWNER_ID:
            if update.callback_query:
                await update.callback_query.answer("⚠️ Admin access required.", show_alert=True)
            return
        
        stats = self.db.get_stats()
        
        text = (
            "⚙️ Admin Panel\n\n"
            f"👥 Total Users: {stats['total_users']}\n"
            f"📁 Total Files: {stats['total_files']}\n"
            f"⏳ Pending Approval: {stats['pending']}\n"
            f"🟢 Running: {stats['running']}\n"
            f"🔴 Stopped: {stats['stopped']}\n"
            f"⚠️ Crashed: {stats['crashed']}\n\n"
            "Select an option:"
        )
        
        keyboard = [
            [InlineKeyboardButton(f"⏳ Pending Approvals ({stats['pending']})", callback_data="admin_pending")],
            [InlineKeyboardButton("📢 Broadcast Message", callback_data="admin_broadcast")],
            [InlineKeyboardButton("📊 View All Projects", callback_data="admin_projects")],
            [InlineKeyboardButton("📊 System Stats", callback_data="admin_stats")],
            [InlineKeyboardButton("🔄 Refresh", callback_data="admin_refresh")],
            [InlineKeyboardButton("🔙 Back to Main", callback_data="main")]
        ]
        
        reply_markup = InlineKeyboardMarkup(keyboard)
        
        if update.callback_query:
            await update.callback_query.edit_message_text(
                text,
                reply_markup=reply_markup
            )
        else:
            await update.message.reply_text(
                text,
                reply_markup=reply_markup
            )

    async def show_admin_pending(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show pending approval projects in admin panel"""
        pending = self.db.get_pending_projects()

        if not pending:
            text = "✅ No files pending approval."
            keyboard = [[InlineKeyboardButton("🔙 Back to Admin", callback_data="admin_panel")]]
            await update.callback_query.edit_message_text(
                text,
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return

        text = "⏳ Pending Approvals\n\n"
        keyboard = []

        for project in pending[:10]:
            user = self.db.get_user(project['user_id'])
            username = user['username'] if user and user['username'] else str(project['user_id'])
            text += f"• ID `{project['id']}`: `{project['filename']}` (User: {username})\n"
            keyboard.append([
                InlineKeyboardButton(f"✅ Approve #{project['id']}", callback_data=f"approve_{project['id']}"),
                InlineKeyboardButton(f"❌ Reject #{project['id']}", callback_data=f"reject_{project['id']}")
            ])

        keyboard.append([InlineKeyboardButton("🔙 Back to Admin", callback_data="admin_panel")])

        await update.callback_query.edit_message_text(
            text,
            parse_mode='Markdown',
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def button_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle all callback queries"""
        query = update.callback_query
        await query.answer()
        
        data = query.data
        user_id = query.from_user.id
        
        # Handle main menu actions
        if data == "main":
            context.user_data['waiting_for_broadcast'] = False
            context.user_data['waiting_for_file'] = False
            context.user_data['waiting_for_command'] = False
            await self.show_main_menu(update, context)
            return
        
        elif data == "upload":
            await query.edit_message_text(
                "📤 Please send your Python file.\n\n"
                "Supported formats: .py, .zip\n"
                f"Max size: {MAX_FILE_SIZE_MB}MB"
            )
            context.user_data['waiting_for_file'] = True
            return
        
        elif data == "files":
            await self.show_files(update, context)
            return
        
        elif data == "stats":
            await self.show_stats(update, context)
            return
        
        elif data == "speed":
            await self.show_speed(update, context)
            return
        
        elif data == "command":
            await self.show_send_command(update, context)
            return
        
        elif data == "updates":
            await query.edit_message_text(
                f"📢 Visit our updates channel: {UPDATES_CHANNEL}\n\n"
                "Stay updated with new features and announcements!"
            )
            return
        
        elif data == "contact":
            handle = OWNER_USERNAME if OWNER_USERNAME.startswith("@") else f"@{OWNER_USERNAME}"
            await query.edit_message_text(
                f"📞 Contact Owner: {handle}\n\n"
                "Feel free to reach out for support or feedback!"
            )
            return
        
        elif data == "admin_panel":
            await self.show_admin_panel(update, context)
            return

        elif data == "admin_pending":
            if user_id != OWNER_ID:
                await query.answer("⚠️ Admin access required.", show_alert=True)
                return
            await self.show_admin_pending(update, context)
            return

        elif data == "admin_broadcast":
            if user_id != OWNER_ID:
                await query.answer("⚠️ Admin access required.", show_alert=True)
                return
            context.user_data['waiting_for_broadcast'] = True
            await query.edit_message_text(
                "📢 Broadcast Mode\n\n"
                "Ab jo bhi message aap bhejenge, wo sabhi bot users ko chala jayega.\n"
                "Cancel karne ke liye Main Menu par wapas jayein.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="main")]])
            )
            return
        
        elif data == "admin_projects":
            await self.show_admin_projects(update, context)
            return
        
        elif data == "admin_stats":
            await self.show_admin_stats(update, context)
            return
        
        elif data == "admin_refresh":
            await self.show_admin_panel(update, context)
            return

        # Handle approve/reject inline buttons
        elif data.startswith("approve_"):
            if user_id != OWNER_ID:
                await query.answer("⚠️ Admin access required.", show_alert=True)
                return
            project_id = int(data.split("_")[1])
            await self._approve_project(project_id, context, query=query)
            return

        elif data.startswith("reject_"):
            if user_id != OWNER_ID:
                await query.answer("⚠️ Admin access required.", show_alert=True)
                return
            project_id = int(data.split("_")[1])
            await self._reject_project(project_id, "Rejected by admin.", context, query=query)
            return
        
        # Handle run Python file from zip
        elif data.startswith("run_py_"):
            parts = data.split("_")
            user_id_from_data = int(parts[2])
            py_file = "_".join(parts[3:])
            
            if user_id_from_data != user_id and user_id != OWNER_ID:
                await query.answer("Access denied.", show_alert=True)
                return
            
            user_dir = self.file_manager.get_user_dir(user_id)
            file_path = user_dir / py_file
            log_path = user_dir / f"{Path(py_file).stem}.log"
            
            if not file_path.exists():
                await query.edit_message_text("File not found.")
                return
            
            if user_id == OWNER_ID:
                project_id = self.db.add_project(user_id, py_file, str(file_path), str(log_path), 0, "stopped", "approved")
                success, pid, error = self.process_manager.start_process(project_id, str(file_path), str(log_path))
                if success:
                    await query.edit_message_text(
                        f"✅ Python script '{py_file}' started!\n\n"
                        f"🆔 PID: {pid}\n\n"
                        f"📜 Logs: {log_path}"
                    )
                else:
                    await query.edit_message_text(f"❌ Failed to start: {error}")
            else:
                project_id = self.db.add_project(user_id, py_file, str(file_path), str(log_path), 0, "pending", "pending")
                await self._notify_owner_for_approval(project_id, query.from_user, py_file, str(file_path), context)
                await query.edit_message_text(
                    f"⏳ '{py_file}' admin approval ke liye bhej di gayi hai!\n"
                    f"Approve hone par aapka script automatically start ho jayega."
                )
            
            await asyncio.sleep(2)
            await self.show_files(update, context)
            return
        
        # Handle project actions
        elif data.startswith("project_"):
            parts = data.split("_")
            project_id = int(parts[1])
            action = parts[2] if len(parts) > 2 else "view"
            
            if action == "view":
                await self.show_project_details(update, context, project_id)
            elif action == "start":
                await self.start_project(update, context, project_id)
            elif action == "stop":
                await self.stop_project(update, context, project_id)
            elif action == "restart":
                await self.restart_project(update, context, project_id)
            elif action == "logs":
                await self.show_logs(update, context, project_id)
            elif action == "delete":
                await self.confirm_delete(update, context, project_id)
            elif action == "info":
                await self.show_project_info(update, context, project_id)
        
        # Handle command selection
        elif data.startswith("command_"):
            project_id = int(data.split("_")[1])
            project = self.db.get_project(project_id)
            
            if not project or project['user_id'] != user_id:
                await query.answer("Access denied.", show_alert=True)
                return
            
            context.user_data['waiting_for_command'] = True
            context.user_data['command_project_id'] = project_id
            
            await query.edit_message_text(
                f"📤 Send command to {project['filename']}\n\n"
                "Type your command and send it as a message:"
            )
            return
        
        # Handle confirmation actions
        elif data.startswith("confirm_"):
            parts = data.split("_")
            project_id = int(parts[1])
            action = parts[2]
            
            if action == "delete":
                await self.delete_project(update, context, project_id)
        
        # Handle back actions
        elif data.startswith("back_to_"):
            back_to = data.replace("back_to_", "")
            if back_to == "files":
                await self.show_files(update, context)
            elif back_to == "main":
                await self.show_main_menu(update, context)

    async def show_files(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show user's files"""
        user_id = update.effective_user.id
        projects = self.db.get_user_projects(user_id)
        
        if not projects:
            text = "📁 You have no files uploaded yet.\n\nUpload your first Python script using the Upload File button!"
            keyboard = [[InlineKeyboardButton("🔙 Back to Main", callback_data="main")]]
            await update.callback_query.edit_message_text(
                text,
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return
        
        text = "📁 Your Files\n\n"
        buttons = []
        
        for project in projects:
            status_emoji = {
                'running': '🟢 Running',
                'stopped': '🔴 Stopped',
                'crashed': '⚠️ Crashed',
                'pending': '⏳ Pending Approval',
                'starting': '⏳ Starting'
            }.get(project['status'], '❓ Unknown')
            
            text += f"🐍 {project['filename']}\n"
            text += f"   Status: {status_emoji}\n"
            
            if project['pid'] > 0:
                text += f"   🆔 PID: {project['pid']}\n"
            
            text += "\n"
            
            row = []
            if project['approval_status'] == 'approved':
                if project['status'] != 'running':
                    row.append(InlineKeyboardButton("▶️ Start", callback_data=f"project_{project['id']}_start"))
                else:
                    row.append(InlineKeyboardButton("🛑 Stop", callback_data=f"project_{project['id']}_stop"))
                row.append(InlineKeyboardButton("🔄 Restart", callback_data=f"project_{project['id']}_restart"))
                buttons.append(row)
            
            row2 = [
                InlineKeyboardButton("📜 Logs", callback_data=f"project_{project['id']}_logs"),
                InlineKeyboardButton("ℹ️ Info", callback_data=f"project_{project['id']}_info")
            ]
            buttons.append(row2)
            
            row3 = [
                InlineKeyboardButton("🗑️ Delete", callback_data=f"project_{project['id']}_delete")
            ]
            buttons.append(row3)
        
        buttons.append([InlineKeyboardButton("🔙 Back to Main", callback_data="main")])
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(buttons)
        )

    async def show_project_details(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Show project details with action buttons"""
        project = self.db.get_project(project_id)
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        status_emoji = {
            'running': '🟢 Running',
            'stopped': '🔴 Stopped',
            'crashed': '⚠️ Crashed',
            'pending': '⏳ Pending Approval',
            'starting': '⏳ Starting'
        }.get(project['status'], '❓ Unknown')
        
        text = (
            f"📄 {project['filename']}\n\n"
            f"Status: {status_emoji}\n"
            f"Approval: {project['approval_status'].title()}\n"
            f"PID: {project['pid'] or 'N/A'}\n"
            f"Restarts: {project['restart_count']}\n"
            f"Created: {project['created_at']}\n"
            f"Started: {project['start_time'] or 'Never'}"
        )
        
        keyboard = [
            [
                InlineKeyboardButton("▶️ Start", callback_data=f"project_{project_id}_start"),
                InlineKeyboardButton("🛑 Stop", callback_data=f"project_{project_id}_stop")
            ],
            [
                InlineKeyboardButton("🔄 Restart", callback_data=f"project_{project_id}_restart"),
                InlineKeyboardButton("📜 Logs", callback_data=f"project_{project_id}_logs")
            ],
            [
                InlineKeyboardButton("ℹ️ More Info", callback_data=f"project_{project_id}_info"),
                InlineKeyboardButton("🗑️ Delete", callback_data=f"project_{project_id}_delete")
            ],
            [InlineKeyboardButton("🔙 Back to Files", callback_data="back_to_files")]
        ]
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def start_project(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Start a project"""
        user_id = update.effective_user.id
        project = self.db.get_project(project_id)
        
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        if project['user_id'] != user_id and user_id != OWNER_ID:
            await update.callback_query.answer("Access denied.", show_alert=True)
            return

        if project['approval_status'] != 'approved' and user_id != OWNER_ID:
            await update.callback_query.answer("⏳ File is waiting for admin approval.", show_alert=True)
            return
        
        if project['status'] == 'running':
            await update.callback_query.answer("Project is already running.", show_alert=True)
            return
        
        # Start process
        success, pid, error = self.process_manager.start_process(
            project_id, project['file_path'], project['log_path']
        )
        
        if success:
            text = f"✅ {project['filename']} started!\n\n🆔 PID: {pid}"
            await update.callback_query.edit_message_text(text)
        else:
            await update.callback_query.edit_message_text(f"❌ Failed to start: {error}")
        
        # Refresh file list
        await asyncio.sleep(2)
        await self.show_files(update, context)

    async def stop_project(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Stop a project"""
        user_id = update.effective_user.id
        project = self.db.get_project(project_id)
        
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        if project['user_id'] != user_id and user_id != OWNER_ID:
            await update.callback_query.answer("Access denied.", show_alert=True)
            return
        
        if project['status'] != 'running':
            await update.callback_query.answer("Project is not running.", show_alert=True)
            return
        
        # Stop process
        success, message = self.process_manager.stop_process(project_id, project['pid'])
        
        if success:
            text = f"🛑 {project['filename']} stopped successfully."
            await update.callback_query.edit_message_text(text)
        else:
            await update.callback_query.edit_message_text(f"❌ Failed to stop: {message}")
        
        # Refresh file list
        await asyncio.sleep(2)
        await self.show_files(update, context)

    async def restart_project(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Restart a project"""
        user_id = update.effective_user.id
        project = self.db.get_project(project_id)
        
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        if project['user_id'] != user_id and user_id != OWNER_ID:
            await update.callback_query.answer("Access denied.", show_alert=True)
            return

        if project['approval_status'] != 'approved' and user_id != OWNER_ID:
            await update.callback_query.answer("⏳ File is waiting for admin approval.", show_alert=True)
            return
        
        await update.callback_query.edit_message_text(f"🔄 Restarting {project['filename']}...")
        
        # Restart process
        success, pid, message = self.process_manager.restart_process(
            project_id, project['file_path'], project['log_path']
        )
        
        if success:
            text = f"✅ {project['filename']} restarted!\n\n🆔 New PID: {pid}"
            await update.callback_query.edit_message_text(text)
        else:
            await update.callback_query.edit_message_text(f"❌ Failed to restart: {message}")
        
        # Refresh file list
        await asyncio.sleep(2)
        await self.show_files(update, context)

    async def show_logs(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Show project logs"""
        user_id = update.effective_user.id
        project = self.db.get_project(project_id)
        
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        if project['user_id'] != user_id and user_id != OWNER_ID:
            await update.callback_query.answer("Access denied.", show_alert=True)
            return
        
        success, content = self.file_manager.get_log_content(project_id, 100)
        
        if not success:
            await update.callback_query.edit_message_text(f"❌ {content}")
            return
        
        if not content.strip():
            await update.callback_query.edit_message_text("Log file is empty.")
            return
        
        # Send log content
        if len(content) > 4000:
            # Send as file
            log_file = Path(project['log_path'])
            if log_file.exists():
                await update.callback_query.message.reply_document(
                    document=open(log_file, 'rb'),
                    filename=f"{project['filename']}.log",
                    caption=f"📜 Logs for {project['filename']}"
                )
                await update.callback_query.delete_message()
        else:
            await update.callback_query.edit_message_text(
                f"📜 Logs for {project['filename']}:\n\n```\n{content}\n```",
                parse_mode='Markdown'
            )
        
        # Add back button
        keyboard = [[InlineKeyboardButton("🔙 Back to Files", callback_data="back_to_files")]]
        await update.callback_query.message.reply_text(
            "Select an option:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def show_project_info(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Show detailed project info"""
        user_id = update.effective_user.id
        project = self.db.get_project(project_id)
        
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        if project['user_id'] != user_id and user_id != OWNER_ID:
            await update.callback_query.answer("Access denied.", show_alert=True)
            return
        
        file_path = Path(project['file_path'])
        log_path = Path(project['log_path'])
        
        status_emoji = {
            'running': '🟢',
            'stopped': '🔴',
            'crashed': '⚠️',
            'pending': '⏳',
            'starting': '⏳'
        }.get(project['status'], '❓')
        
        text = (
            f"📄 File Info\n\n"
            f"📝 Name: {project['filename']}\n"
            f"📦 Size: {file_path.stat().st_size / 1024:.1f} KB\n"
            f"Status: {status_emoji} {project['status'].title()}\n"
            f"Approval: {project['approval_status'].title()}\n"
            f"🆔 PID: {project['pid'] or 'N/A'}\n"
            f"🔄 Restarts: {project['restart_count']}\n"
            f"📁 Path: {project['file_path']}\n"
            f"📜 Log: {project['log_path']}\n"
            f"📅 Created: {project['created_at']}\n"
            f"⏰ Started: {project['start_time'] or 'Never'}\n"
            f"💾 Log Size: {log_path.stat().st_size / 1024:.1f} KB" if log_path.exists() else "No log file"
        )
        
        keyboard = [
            [InlineKeyboardButton("🔙 Back to Files", callback_data="back_to_files")]
        ]
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def confirm_delete(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Confirm project deletion"""
        project = self.db.get_project(project_id)
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        keyboard = [
            [
                InlineKeyboardButton("✅ Confirm Delete", callback_data=f"confirm_{project_id}_delete"),
                InlineKeyboardButton("❌ Cancel", callback_data=f"project_{project_id}_view")
            ]
        ]
        
        await update.callback_query.edit_message_text(
            f"⚠️ Are you sure you want to delete {project['filename']}?\n\n"
            "This will remove the file and all logs.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def delete_project(self, update: Update, context: ContextTypes.DEFAULT_TYPE, project_id: int):
        """Delete a project"""
        user_id = update.effective_user.id
        project = self.db.get_project(project_id)
        
        if not project:
            await update.callback_query.edit_message_text("Project not found.")
            return
        
        if project['user_id'] != user_id and user_id != OWNER_ID:
            await update.callback_query.answer("Access denied.", show_alert=True)
            return
        
        success, message = self.file_manager.delete_file(project_id, user_id, is_admin=(user_id == OWNER_ID))
        
        if success:
            await update.callback_query.edit_message_text(f"✅ {message}")
        else:
            await update.callback_query.edit_message_text(f"❌ {message}")
        
        # Refresh file list
        await asyncio.sleep(2)
        await self.show_files(update, context)

    async def show_stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show statistics"""
        stats = self.db.get_stats()
        
        # System stats
        cpu_percent = psutil.cpu_percent(interval=0.5)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage('/')
        
        # Bot uptime
        if hasattr(self, 'start_time'):
            uptime = datetime.now() - self.start_time
            uptime_str = str(uptime).split('.')[0]
        else:
            uptime_str = "N/A"
        
        text = (
            "📊 Statistics\n\n"
            "👥 Users:\n"
            f"• Total Users: {stats['total_users']}\n\n"
            "📁 Files:\n"
            f"• Total Files: {stats['total_files']}\n"
            f"• Running: {stats['running']}\n"
            f"• Stopped: {stats['stopped']}\n"
            f"• Crashed: {stats['crashed']}\n"
            f"• Pending Approval: {stats['pending']}\n\n"
            "💻 System:\n"
            f"• CPU Usage: {cpu_percent:.1f}%\n"
            f"• RAM Usage: {memory.percent:.1f}% ({memory.used / (1024**3):.1f}/{memory.total / (1024**3):.1f} GB)\n"
            f"• Disk Usage: {disk.percent:.1f}% ({disk.used / (1024**3):.1f}/{disk.total / (1024**3):.1f} GB)\n"
            f"• Running Processes: {stats['running']}\n\n"
            f"⏰ Bot Uptime: {uptime_str}\n\n"
            "🔄 Auto-restart: Enabled" if AUTO_RESTART_CRASHED else "🔄 Auto-restart: Disabled"
        )
        
        keyboard = [
            [InlineKeyboardButton("🔄 Refresh", callback_data="stats")],
            [InlineKeyboardButton("🔙 Back to Main", callback_data="main")]
        ]
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def show_speed(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show bot speed"""
        start_time = time.time()
        
        # Simulate a simple operation
        await asyncio.sleep(0.1)
        
        elapsed_ms = (time.time() - start_time) * 1000
        
        text = f"⚡ Bot Speed\n\n🏓 Pong: {elapsed_ms:.0f} ms\n\n"
        text += "The bot is running smoothly!"
        
        keyboard = [[InlineKeyboardButton("🔙 Back to Main", callback_data="main")]]
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def show_send_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show send command interface"""
        user_id = update.effective_user.id
        projects = self.db.get_user_projects(user_id)
        running_projects = [p for p in projects if p['status'] == 'running']
        
        if not running_projects:
            text = "⚠️ You have no running projects.\n\nStart a project first to send commands."
            keyboard = [[InlineKeyboardButton("🔙 Back to Main", callback_data="main")]]
            await update.callback_query.edit_message_text(
                text,
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return
        
        text = "📤 Send Command\n\nSelect a running project to send a command:"
        keyboard = []
        
        for project in running_projects:
            keyboard.append([
                InlineKeyboardButton(f"🐍 {project['filename']}", callback_data=f"command_{project['id']}")
            ])
        
        keyboard.append([InlineKeyboardButton("🔙 Back to Main", callback_data="main")])
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def handle_file_upload(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle file upload"""
        if not context.user_data.get('waiting_for_file'):
            return
        
        user_id = update.effective_user.id
        document = update.message.document
        
        if not document:
            await update.message.reply_text("Please send a file, not a message.")
            return
        
        # Check file type
        filename = document.file_name
        if not filename.endswith(('.py', '.zip')):
            await update.message.reply_text("❌ Only .py and .zip files are allowed.")
            return
        
        # Download file
        await update.message.reply_text(f"📥 Downloading '{filename}'...")
        
        file = await document.get_file()
        file_content = await file.download_as_bytearray()
        
        # Save file
        success, file_path, error = self.file_manager.save_file(user_id, filename, file_content)
        
        if not success:
            await update.message.reply_text(f"❌ {error}")
            return
        
        await update.message.reply_text(f"✅ Downloaded '{filename}'. Processing...")
        
        # Handle zip file
        if filename.endswith('.zip'):
            success, message, python_files = self.file_manager.extract_zip(user_id, file_path)
            if not success:
                await update.message.reply_text(f"❌ {message}")
                return
            
            await update.message.reply_text(f"✅ {message}")
            
            if python_files:
                # Show main file selection
                keyboard = []
                for py_file in python_files:
                    keyboard.append([
                        InlineKeyboardButton(
                            f"▶️ {py_file}", 
                            callback_data=f"run_py_{user_id}_{py_file}"
                        )
                    ])
                keyboard.append([InlineKeyboardButton("❌ Cancel", callback_data="main")])
                
                await update.message.reply_text(
                    "Select the main Python file to submit:",
                    reply_markup=InlineKeyboardMarkup(keyboard)
                )
            else:
                await update.message.reply_text("No Python files found in the archive.")
            context.user_data['waiting_for_file'] = False
            return
        
        # Handle Python file
        log_path = Path(file_path).parent / f"{Path(filename).stem}.log"

        if user_id == OWNER_ID:
            project_id = self.db.add_project(user_id, filename, file_path, str(log_path), 0, "stopped", "approved")
            user_dir = self.file_manager.get_user_dir(user_id)
            req_file = user_dir / 'requirements.txt'
            if req_file.exists():
                await update.message.reply_text("📦 Installing dependencies from requirements.txt...")
                success, message = self.file_manager.install_requirements(user_id)
                await update.message.reply_text(f"✅ {message}" if success else f"❌ {message}")
            
            success, pid, error = self.process_manager.start_process(project_id, file_path, str(log_path))
            if success:
                await update.message.reply_text(
                    f"✅ Python script '{filename}' started!\n\n"
                    f"🆔 PID: {pid}\n\n"
                    f"📜 Logs: {log_path}"
                )
            else:
                self.db.update_project_status(project_id, "crashed")
                await update.message.reply_text(f"❌ Failed to start: {error}")
        else:
            project_id = self.db.add_project(user_id, filename, file_path, str(log_path), 0, "pending", "pending")
            await self._notify_owner_for_approval(project_id, update.effective_user, filename, file_path, context)
            await update.message.reply_text(
                f"⏳ Your file '{filename}' has been submitted for admin approval.\n\n"
                f"🔢 Project ID: {project_id}\n"
                f"Approve hone par aapko notification mil jayega aur script start ho jayegi."
            )
        
        context.user_data['waiting_for_file'] = False
        await self.show_main_menu(update, context)

    async def handle_command_input(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle text inputs for broadcast or running project commands"""
        user_id = update.effective_user.id

        # Broadcast input from owner
        if context.user_data.get('waiting_for_broadcast') and user_id == OWNER_ID:
            context.user_data['waiting_for_broadcast'] = False
            await self._send_broadcast(update.message.text, update, context)
            return

        if not context.user_data.get('waiting_for_command'):
            return
        
        project_id = context.user_data.get('command_project_id')
        
        if not project_id:
            await update.message.reply_text("No project selected.")
            return
        
        project = self.db.get_project(project_id)
        if not project or project['user_id'] != user_id:
            await update.message.reply_text("Project not found or access denied.")
            return
        
        command = update.message.text
        
        # Send command to process
        success, message = self.process_manager.send_stdin(project['pid'], command)
        
        if success:
            await update.message.reply_text(f"✅ Command sent to {project['filename']}\n\n📤 {command}")
        else:
            await update.message.reply_text(f"❌ {message}")
        
        context.user_data['waiting_for_command'] = False
        context.user_data['command_project_id'] = None

    async def show_admin_projects(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show all projects in admin panel"""
        all_projects = self.db.get_all_projects()
        
        if not all_projects:
            text = "No projects found."
            keyboard = [[InlineKeyboardButton("🔙 Back to Admin", callback_data="admin_panel")]]
            await update.callback_query.edit_message_text(
                text,
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return
        
        text = "📊 All Projects\n\n"
        
        for project in all_projects:
            user = self.db.get_user(project['user_id'])
            username = user['username'] if user else "Unknown"
            
            status_emoji = {
                'running': '🟢',
                'stopped': '🔴',
                'crashed': '⚠️',
                'pending': '⏳',
                'starting': '⏳'
            }.get(project['status'], '❓')
            
            text += f"{status_emoji} {project['filename']} (User: {username})\n"
            text += f"   ID: {project['id']} | PID: {project['pid'] or 'N/A'} | {project['approval_status']}\n\n"
        
        keyboard = [
            [InlineKeyboardButton("🔄 Refresh", callback_data="admin_projects")],
            [InlineKeyboardButton("🔙 Back to Admin", callback_data="admin_panel")]
        ]
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def show_admin_stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show detailed admin stats"""
        stats = self.db.get_stats()
        users = self.db.get_all_users()
        
        # System stats
        cpu_percent = psutil.cpu_percent(interval=0.5)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage('/')
        
        text = (
            "📊 System Statistics\n\n"
            "👥 Users:\n"
            f"• Total Users: {stats['total_users']}\n\n"
            "📁 Projects:\n"
            f"• Total Files: {stats['total_files']}\n"
            f"• Pending Approval: {stats['pending']}\n"
            f"• Running: {stats['running']}\n"
            f"• Stopped: {stats['stopped']}\n"
            f"• Crashed: {stats['crashed']}\n\n"
            "💻 System:\n"
            f"• CPU Usage: {cpu_percent:.1f}%\n"
            f"• RAM Usage: {memory.percent:.1f}% ({memory.used / (1024**3):.1f}/{memory.total / (1024**3):.1f} GB)\n"
            f"• Disk Usage: {disk.percent:.1f}% ({disk.used / (1024**3):.1f}/{disk.total / (1024**3):.1f} GB)\n\n"
            "👤 Users List:\n"
        )
        
        for user in users[:10]:  # Show first 10 users
            text += f"• {user['username'] or user['first_name']} (ID: {user['user_id']})\n"
        
        if len(users) > 10:
            text += f"... and {len(users) - 10} more users\n"
        
        keyboard = [
            [InlineKeyboardButton("🔄 Refresh", callback_data="admin_stats")],
            [InlineKeyboardButton("🔙 Back to Admin", callback_data="admin_panel")]
        ]
        
        await update.callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def post_init(self, application):
        """Called after application is initialized"""
        logger.info("Bot initialized, starting monitoring...")
        await self.start_monitoring()

    def run(self):
        """Run the bot"""
        logger.info("Starting Python Hosting Bot...")
        
        # Add post_init handler
        self.application.post_init = self.post_init
        
        # Run the application
        self.application.run_polling(allowed_updates=Update.ALL_TYPES)

# ==================================================
# MAIN ENTRY POINT
# ==================================================

def main():
    """Main entry point"""
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("ERROR: Please set BOT_TOKEN in the configuration section.")
        sys.exit(1)
    
    # Create bot instance
    bot = HostingBot(BOT_TOKEN)
    
    # Run bot
    bot.run()

if __name__ == "__main__":
    main()
