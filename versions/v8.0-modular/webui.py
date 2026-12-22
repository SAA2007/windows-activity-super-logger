from flask import Flask, render_template_string, request, send_file, jsonify, session, redirect, url_for
import os
import sqlite3
import logging
import tkinter as tk
from tkinter import filedialog
from datetime import datetime
from functools import wraps

class WebUIManager:
    def __init__(self, config, db_manager, ocr_manager=None, capture_manager=None):
        self.config = config
        self.db = db_manager
        self.ocr = ocr_manager
        self.capture = capture_manager
        self.app = Flask(__name__)
        self.app.secret_key = os.urandom(24) # Secure random key for sessions
        self.app.jinja_env.filters['timestamp_to_time'] = lambda ts: datetime.fromtimestamp(ts).strftime('%H:%M:%S')
        self._setup_theme()
        self._setup_routes()

    def _setup_theme(self):
        self.THEME_CSS = """
            :root {
                --bg-color: #1e1e1e;
                --text-color: #e0e0e0;
                --card-bg: #252526;
                --border-color: #333;
                --hover-bg: #37373d;
                --accent-color: #007acc;
                --link-color: #4da6ff;
                --input-bg: #333;
                --input-border: #555;
            }
            body.light-mode {
                --bg-color: #f0f2f5;
                --text-color: #333;
                --card-bg: #ffffff;
                --border-color: #ddd;
                --hover-bg: #e4e6eb;
                --accent-color: #1877f2;
                --link-color: #1877f2;
                --input-bg: #fff;
                --input-border: #ccc;
            }
            body { font-family: 'Segoe UI', sans-serif; background: var(--bg-color); color: var(--text-color); transition: background 0.3s, color 0.3s; }
            .theme-toggle { position: fixed; top: 20px; right: 20px; background: var(--card-bg); border: 1px solid var(--border-color); color: var(--text-color); padding: 8px 12px; border-radius: 20px; cursor: pointer; z-index: 1000; box-shadow: 0 2px 5px rgba(0,0,0,0.2); }
            .theme-toggle:hover { background: var(--hover-bg); }
        """
        self.THEME_JS = """
            <button class="theme-toggle" onclick="toggleTheme()">🌓 Theme</button>
            <script>
                function toggleTheme() {
                    document.body.classList.toggle('light-mode');
                    const isLight = document.body.classList.contains('light-mode');
                    localStorage.setItem('theme', isLight ? 'light' : 'dark');
                }
                // Load saved theme
                if (localStorage.getItem('theme') === 'light') {
                    document.body.classList.add('light-mode');
                }
            </script>
        """

    def run(self):
        host = self.config.get("webui_host", "127.0.0.1")
        port = self.config.get("webui_port", 5000)
        self.app.run(host=host, port=port, debug=False, use_reloader=False)

    def _login_required(self, f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not session.get('logged_in'):
                return redirect(url_for('login', next=request.url))
            return f(*args, **kwargs)
        return decorated_function

    def _setup_routes(self):
        @self.app.route("/login", methods=["GET", "POST"])
        def login():
            if request.method == "POST":
                username = request.form.get("username")
                password = request.form.get("password")
                
                conf_user = self.config.get("webui_username", "admin")
                conf_pass = self.config.get("webui_password", "admin")
                
                if username == conf_user and password == conf_pass:
                    session['logged_in'] = True
                    return redirect(request.args.get("next") or url_for("index"))
                else:
                    return render_template_string("""
                        <!DOCTYPE html>
                        <html>
                        <head>
                            <title>Login Failed</title>
                            <style>
                                body { font-family: 'Segoe UI', sans-serif; background: #1e1e1e; color: #e0e0e0; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }
                                .card { background: #252526; padding: 40px; border-radius: 8px; box-shadow: 0 4px 6px rgba(0,0,0,0.3); text-align: center; }
                                input { background: #333; color: #fff; border: 1px solid #555; padding: 10px; margin-bottom: 15px; width: 200px; border-radius: 4px; }
                                button { background: #007acc; color: white; border: none; padding: 10px 20px; cursor: pointer; border-radius: 4px; width: 100%; }
                                button:hover { background: #005f9e; }
                            </style>
                        </head>
                        <body>
                            <div class="card">
                                <h2 style="color: #ff4d4d;">Invalid Credentials</h2>
                                <form method='post' action="{{ url_for('login', next=request.args.get('next')) }}">
                                    <input name='username' placeholder='Username' required><br>
                                    <input type='password' name='password' placeholder='Password' required><br>
                                    <button type='submit'>Try Again</button>
                                </form>
                            </div>
                        </body>
                        </html>
                    """)
            
            return render_template_string("""
                <!DOCTYPE html>
                <html>
                <head>
                    <title>Login</title>
                    <style>
                        body { font-family: 'Segoe UI', sans-serif; background: #1e1e1e; color: #e0e0e0; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }
                        .card { background: #252526; padding: 40px; border-radius: 8px; box-shadow: 0 4px 6px rgba(0,0,0,0.3); text-align: center; }
                        input { background: #333; color: #fff; border: 1px solid #555; padding: 10px; margin-bottom: 15px; width: 200px; border-radius: 4px; }
                        button { background: #007acc; color: white; border: none; padding: 10px 20px; cursor: pointer; border-radius: 4px; width: 100%; }
                        button:hover { background: #005f9e; }
                    </style>
                </head>
                <body>
                    <div class="card">
                        <h2>Super Logger V8</h2>
                        <form method="post">
                            <input name="username" placeholder="Username" required><br>
                            <input type="password" name="password" placeholder="Password" required><br>
                            <button type="submit">Login</button>
                        </form>
                    </div>
                </body>
                </html>
            """)

        @self.app.route("/logout")
        def logout():
            session.clear()
            return redirect(url_for("login"))

        @self.app.route("/")
        @self._login_required
        def index():
            return render_template_string("""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Super Logger V8</title>
                <style>
                    {{ theme_css|safe }}
                    body { padding: 20px; }
                    a { color: var(--link-color); text-decoration: none; margin-right: 20px; font-size: 1.1em; }
                    a:hover { text-decoration: underline; }
                    .container { max-width: 800px; margin: 0 auto; text-align: center; }
                    h1 { border-bottom: 1px solid var(--border-color); padding-bottom: 20px; margin-bottom: 40px; }
                    .card { background: var(--card-bg); padding: 20px; border-radius: 8px; margin-bottom: 20px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); }
                    .logout { color: #ff4d4d; float: right; font-size: 0.9em; }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                <div class="container">
                    <a href="/logout" class="logout">Logout</a>
                    <h1>Super Logger V8</h1>
                    <div class="card">
                        <nav>
                            <a href="/timeline">📅 Timeline</a>
                            <a href="/viewer">📺 Viewer</a>
                            <a href="/summary">📊 Summary</a>
                            <a href="/heatmap">🔥 Heatmap</a>
                            <a href="/search">🔍 Search</a>
                            <a href="/export">💾 Export</a>
                            <a href="/config">⚙️ Configuration</a>
                        </nav>
                    </div>
                    <div class="card" style="margin-top: 20px; text-align: left;">
                        <h3>System Controls</h3>
                        <div style="display: flex; gap: 10px; margin-top: 10px;">
                            <button onclick="suspend(10)" style="background: var(--accent-color); color: white; border: none; padding: 10px 15px; cursor: pointer; border-radius: 4px;">⏸️ Suspend 10m</button>
                            <button onclick="suspend(60)" style="background: var(--accent-color); color: white; border: none; padding: 10px 15px; cursor: pointer; border-radius: 4px;">⏸️ Suspend 1h</button>
                            <button onclick="shutdown()" style="background: #ff4d4d; color: white; border: none; padding: 10px 15px; cursor: pointer; border-radius: 4px;">🛑 Shutdown</button>
                        </div>
                    </div>
                </div>
                
                <script>
                    function suspend(mins) {
                        if(confirm('Suspend tracking for ' + mins + ' minutes?')) {
                            fetch('/api/suspend', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json'},
                                body: JSON.stringify({minutes: mins})
                            }).then(r => r.json()).then(d => alert(d.success ? 'Suspended!' : 'Failed'));
                        }
                    }
                    function shutdown() {
                        if(confirm('Are you sure you want to shutdown Super Logger completely?')) {
                            fetch('/api/shutdown', {method: 'POST'})
                            .then(() => {
                                document.body.innerHTML = '<h2 style="text-align:center;margin-top:50px;">Super Logger has been shut down. You can close this window.</h2>';
                            }).catch(() => {
                                document.body.innerHTML = '<h2 style="text-align:center;margin-top:50px;">Super Logger has been shut down. You can close this window.</h2>';
                            });
                        }
                    }
                </script>
            </body>
            </html>
            """, theme_css=self.THEME_CSS, theme_js=self.THEME_JS)

        @self.app.route("/config", methods=["GET", "POST"])
        @self._login_required
        def config_page():
            tooltips = {
                "base_folder": "Where screenshots and logs are saved.",
                "screenshot_interval": "Seconds between screenshots.",
                "min_free_space_gb": "Stop capturing if disk space is below this (GB).",
                "log_keys": "Enable/Disable keystroke logging.",
                "log_mouse": "Enable/Disable mouse movement logging.",
                "log_overlay": "Draw info (keys/mouse) on screenshots.",
                "draw_timestamp": "Draw red timestamp on top-left of screenshots.",
                "webui_host": "IP address for Web UI (127.0.0.1 for local).",
                "webui_port": "Port for Web UI.",
                "webui_username": "Login username.",
                "webui_password": "Login password.",
                "mouse_trail_thickness": "Thickness of mouse trails in Viewer (default 5).",
                "mouse_trail_min_opacity": "Minimum opacity of mouse trails (0-100).",
                "search_history_limit": "Number of recent searches to save."
            }

            if request.method == "POST":
                action = request.form.get("action")
                if action == "browse":
                    root = tk.Tk()
                    root.withdraw()
                    root.attributes('-topmost', True)
                    folder = filedialog.askdirectory()
                    root.destroy()
                    if folder:
                        self.config.set("base_folder", folder)
                    return "Folder updated! <a href='/config'>Back</a>"
                
                new_conf = {}
                for k, v in request.form.items():
                    if k == "action": continue
                    if v.lower() == "true": new_conf[k] = True
                    elif v.lower() == "false": new_conf[k] = False
                    elif v.isdigit(): new_conf[k] = int(v)
                    else: new_conf[k] = v
                self.config.update(new_conf)
                return "Config updated! <a href='/config'>Back</a>"

            form_html = ""
            for k, v in self.config.config.items():
                tip = tooltips.get(k, "")
                if k == "base_folder":
                    form_html += f"""
                    <div class="form-group">
                        <label title="{tip}">{k} ℹ️</label>
                        <div style="display:flex; gap:10px;">
                            <input name='{k}' value='{v}' style="flex:1;">
                            <button type="submit" name="action" value="browse">Browse</button>
                        </div>
                        <div class="help-text">{tip}</div>
                    </div>"""
                else:
                    form_html += f"""
                    <div class="form-group">
                        <label title="{tip}">{k} ℹ️</label>
                        <input name='{k}' value='{v}'>
                        <div class="help-text">{tip}</div>
                    </div>"""

            return render_template_string("""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Configuration</title>
                <style>
                    {{ theme_css|safe }}
                    body { padding: 20px; }
                    .container { max-width: 800px; margin: 0 auto; }
                    .card { background: var(--card-bg); padding: 20px; border-radius: 8px; margin-bottom: 20px; }
                    .form-group { margin-bottom: 15px; }
                    label { display: block; margin-bottom: 5px; font-weight: bold; }
                    input { width: 100%; padding: 8px; background: var(--input-bg); color: var(--text-color); border: 1px solid var(--input-border); border-radius: 4px; }
                    button { background: var(--accent-color); color: white; border: none; padding: 10px 20px; border-radius: 4px; cursor: pointer; }
                    button:hover { opacity: 0.9; }
                    .help-text { font-size: 0.85em; opacity: 0.7; margin-top: 4px; }
                    nav a { margin-right: 15px; text-decoration: none; color: var(--link-color); }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                <div class="container">
                    <h1>Configuration</h1>
                    <div class="card">
                        <nav>
                            <a href="/">Home</a>
                            <a href="/timeline">Timeline</a>
                            <a href="/viewer">Viewer</a>
                            <a href="/summary">Summary</a>
                            <a href="/heatmap">Heatmap</a>
                            <a href="/search">Search</a>
                        </nav>
                    </div>
                    <div class="card">
                        <form method="post">
                            {{ form|safe }}
                            <div style="margin-top: 20px;">
                                <button type="submit">Save Configuration</button>
                            </div>
                        </form>
                    </div>
                </div>
            </body>
            </html>
            """, theme_css=self.THEME_CSS, theme_js=self.THEME_JS, form=form_html)

        @self.app.route("/timeline")
        @self._login_required
        def timeline():
            return render_template_string("""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Timeline (WIP)</title>
                <style>
                    {{ theme_css|safe }}
                    body { padding: 20px; display: flex; flex-direction: column; height: 100vh; box-sizing: border-box; }
                    .container { max-width: 100%; flex: 1; display: flex; flex-direction: column; }
                    .card { background: var(--card-bg); padding: 20px; border-radius: 8px; margin-bottom: 20px; }
                    nav a { margin-right: 15px; text-decoration: none; color: var(--link-color); }
                    #timeline-container { 
                        flex: 1; 
                        overflow-y: auto; 
                        background: var(--card-bg); 
                        border-radius: 8px; 
                        padding: 20px; 
                        box-shadow: 0 4px 6px rgba(0,0,0,0.1); 
                    }
                    .timeline-block {
                        display: flex;
                        align-items: center;
                        padding: 10px;
                        margin-bottom: 10px;
                        background: var(--input-bg);
                        border-left: 5px solid var(--accent-color);
                        border-radius: 4px;
                        cursor: pointer;
                        transition: background 0.2s;
                    }
                    .timeline-block:hover { background: var(--hover-bg); }
                    .time-range { font-weight: bold; width: 160px; color: var(--link-color); }
                    .app-name { flex: 1; font-size: 1.1em; }
                    .duration { color: #888; font-size: 0.9em; }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                <div class="container">
                    <h1>Activity Timeline (Last 24h)</h1>
                    <div class="card">
                        <nav>
                            <a href="/">Home</a>
                            <a href="/viewer">Viewer</a>
                            <a href="/summary">Summary</a>
                            <a href="/heatmap">Heatmap</a>
                            <a href="/search">Search</a>
                            <a href="/export">Export</a>
                            <a href="/config">Configuration</a>
                        </nav>
                    </div>
                    <div id="timeline-container">
                        <div id="loading">Loading timeline data...</div>
                    </div>
                </div>
                <script>
                    function formatTime(ts) {
                        return new Date(ts * 1000).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'});
                    }
                    function formatDuration(seconds) {
                        if (seconds < 60) return seconds.toFixed(0) + 's';
                        let m = Math.floor(seconds / 60);
                        if (m < 60) return m + 'm';
                        let h = Math.floor(m / 60);
                        m = m % 60;
                        return h + 'h ' + m + 'm';
                    }

                    fetch('/api/timeline')
                        .then(r => r.json())
                        .then(data => {
                            const container = document.getElementById('timeline-container');
                            if(!data || data.length === 0) {
                                container.innerHTML = '<div style="padding:20px; color:#888;">No activity logged in the last 24 hours.</div>';
                                return;
                            }
                            
                            let html = '';
                            // Group small blocks or just show all
                            data.reverse().forEach(block => {
                                const duration = block.end - block.start;
                                if(duration < 5) return; // Skip sub-5-second blips
                                
                                html += `
                                <div class="timeline-block" onclick="window.location.href='/viewer?ts=' + ${block.start}">
                                    <div class="time-range">${formatTime(block.start)} - ${formatTime(block.end)}</div>
                                    <div class="app-name">${block.app || 'Unknown'}</div>
                                    <div class="duration">${formatDuration(duration)}</div>
                                </div>`;
                            });
                            container.innerHTML = html;
                        });
                </script>
            </body>
            </html>
            """, theme_css=self.THEME_CSS, theme_js=self.THEME_JS)

        @self.app.route("/viewer")
        @self._login_required
        def viewer():
            # Default to today
            now = datetime.now()
            default_date = now.strftime("%Y-%m-%d")
            default_time_start = "00:00"
            default_time_end = "23:59"
            
            # Get configs
            trail_thickness = self.config.get("mouse_trail_thickness", 5)
            trail_min_opacity = self.config.get("mouse_trail_min_opacity", 10)
            
            return render_template_string("""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Viewer</title>
                <style>
                    {{ theme_css|safe }}
                    body { margin: 0; display: flex; flex-direction: column; height: 100vh; overflow: hidden; }
                    
                    /* Top Control Bar */
                    #top-bar { 
                        height: 60px; 
                        background: var(--card-bg); 
                        border-bottom: 1px solid var(--border-color); 
                        display: flex; 
                        align-items: center; 
                        padding: 0 20px; 
                        gap: 15px;
                        flex-shrink: 0;
                    }
                    
                    .control-group { display: flex; align-items: center; gap: 8px; }
                    input[type=date], input[type=time], input[type=number] { 
                        background: var(--input-bg); 
                        color: var(--text-color); 
                        border: 1px solid var(--input-border); 
                        padding: 5px; 
                        border-radius: 4px;
                    }
                    
                    button { 
                        background: var(--input-bg); 
                        color: var(--text-color); 
                        border: 1px solid var(--input-border); 
                        padding: 6px 12px; 
                        cursor: pointer; 
                        border-radius: 4px; 
                        font-weight: 500;
                    }
                    button:hover { background: var(--hover-bg); }
                    button.primary { background: var(--accent-color); border-color: var(--accent-color); color: white; }
                    
                    /* Main Layout */
                    #content { 
                        flex: 1; 
                        display: flex; 
                        overflow: hidden; 
                        height: calc(100vh - 110px); /* 60px top + 50px bottom */
                        box-sizing: border-box;
                    }
                    
                    /* Sidebar List */
                    #sidebar { 
                        width: 250px; 
                        background: var(--bg-color); 
                        border-right: 1px solid var(--border-color); 
                        display: flex; 
                        flex-direction: column; 
                        box-sizing: border-box;
                    }
                    #list-header { padding: 10px; font-weight: bold; border-bottom: 1px solid var(--border-color); font-size: 0.9em; color: #888; }
                    #list { flex: 1; overflow-y: auto; }
                    .event-item { padding: 10px; border-bottom: 1px solid var(--border-color); cursor: pointer; font-size: 0.9em; }
                    .event-item:hover { background: var(--hover-bg); }
                    .event-item.active { background: var(--accent-color); color: white; }
                    
                    /* Preview Area */
                    #preview-container { 
                        flex: 1; 
                        background: #000; 
                        display: flex; 
                        align-items: center; 
                        justify-content: center; 
                        position: relative; 
                        overflow: hidden; 
                        box-sizing: border-box;
                    }
                    /* Ensure image fits within container */
                    img { 
                        max-width: 100%; 
                        max-height: 100%; 
                        object-fit: contain; 
                        display: block; 
                    }
                    #mouse-canvas {
                        position: absolute;
                        top: 0;
                        left: 0;
                        pointer-events: none;
                    }
                    
                    /* Bottom Controls */
                    #bottom-controls {
                        height: 50px;
                        background: var(--card-bg);
                        border-top: 1px solid var(--border-color);
                        display: flex; 
                        align-items: center; 
                        justify-content: center; 
                        gap: 20px;
                        flex-shrink: 0; 
                        z-index: 100; /* High z-index to stay on top */
                        box-sizing: border-box;
                    }
                    input[type=range] { width: 400px; }
                    
                    #metadata { 
                        position: absolute; 
                        bottom: 20px; 
                        left: 20px; 
                        background: rgba(0,0,0,0.7); 
                        padding: 10px; 
                        border-radius: 5px; 
                        color: white; 
                        pointer-events: none;
                        z-index: 50;
                    }
                    
                    /* Move Theme Toggle to avoid overlap */
                    .theme-toggle { top: auto !important; bottom: 20px !important; right: 20px !important; }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                
                <div id="top-bar">
                    <a href="/" style="text-decoration:none; color:var(--accent-color); font-weight:bold; margin-right:10px;">&larr; Home</a>
                    
                    <div class="control-group">
                        <label>Start:</label>
                        <input type="date" id="start-date" value="{{ default_date }}">
                        <input type="time" id="start-time" value="{{ default_time_start }}">
                    </div>
                    
                    <div class="control-group">
                        <label>End:</label>
                        <input type="date" id="end-date" value="{{ default_date }}">
                        <input type="time" id="end-time" value="{{ default_time_end }}">
                    </div>
                    
                    <button class="primary" onclick="loadRange()">Load Range</button>
                    
                    <div style="flex:1"></div>
                    
                    <div class="control-group">
                        <label>FPS:</label>
                        <input type="number" id="fps-input" value="10" min="1" max="60" style="width:50px">
                    </div>
                    
                    <div class="control-group">
                        <label>Trail Thick:</label>
                        <input type="range" id="trail-thick" min="1" max="20" value="{{ trail_thickness }}" style="width:60px" oninput="redrawCanvas()">
                    </div>
                    <div class="control-group">
                        <label>Trail Opac:</label>
                        <input type="range" id="trail-opac" min="10" max="255" value="{{ trail_min_opacity }}" style="width:60px" oninput="redrawCanvas()">
                    </div>
                    
                    <label style="display:flex; align-items:center; gap:5px; cursor:pointer;">
                        <input type="checkbox" id="loop-check"> Loop
                    </label>
                    
                    <button onclick="exportVideo()">Export MP4</button>
                </div>

                <div id="content">
                    <div id="sidebar">
                        <div id="list-header">Images: <span id="image-count">0</span></div>
                        <div id="list"></div>
                    </div>
                    <div id="preview-container">
                        <div style="position:relative; display:inline-block; max-width:100%; max-height:100%;">
                            <img id="preview" src="" alt="No images loaded">
                            <canvas id="mouse-canvas"></canvas>
                        </div>
                        <div id="metadata" style="display:none"></div>
                    </div>
                    <div id="keystrokes-panel" style="width: 250px; background: var(--card-bg); border-left: 1px solid var(--border-color); padding: 15px; overflow-y: auto; flex-shrink: 0;">
                        <h3 style="margin-top:0; border-bottom:1px solid var(--border-color); padding-bottom:10px; font-size:1em;">Keystrokes</h3>
                        <div id="keys-content" style="font-family: monospace; white-space: pre-wrap; color: var(--link-color); font-size: 1.1em; line-height: 1.5;"></div>
                    </div>
                </div>

                <div id="bottom-controls">
                    <button onclick="prev()">&#9664;</button>
                    <button id="play-btn" onclick="togglePlay()">&#9658; Play</button>
                    <button onclick="next()">&#9654;</button>
                    <input type="range" id="timeline" min="0" max="0" value="0" oninput="seek(this.value)">
                </div>

                <script>
                    let items = [];
                    let currentIndex = -1;
                    let isPlaying = false;
                    let playInterval = null;
                    
                    // Load configs from local storage (or fallback to backend defaults)
                    const savedFps = localStorage.getItem('viewer_fps');
                    if(savedFps) document.getElementById('fps-input').value = savedFps;
                    
                    const savedThick = localStorage.getItem('viewer_trail_thick');
                    if(savedThick) document.getElementById('trail-thick').value = savedThick;

                    const savedOpac = localStorage.getItem('viewer_trail_opac');
                    if(savedOpac) document.getElementById('trail-opac').value = savedOpac;
                    
                    document.getElementById('fps-input').addEventListener('change', (e) => {
                        localStorage.setItem('viewer_fps', e.target.value);
                        if(isPlaying) {
                            stopPlay();
                            startPlay();
                        }
                    });

                    function redrawCanvas() {
                        localStorage.setItem('viewer_trail_thick', document.getElementById('trail-thick').value);
                        localStorage.setItem('viewer_trail_opac', document.getElementById('trail-opac').value);
                        if(currentIndex >= 0 && currentIndex < items.length) {
                            const item = items[currentIndex];
                            const canvas = document.getElementById('mouse-canvas');
                            drawMouseTrail(item.mouse_trail, canvas);
                        }
                    }

                    async function loadRange() {
                        const sDate = document.getElementById('start-date').value;
                        const sTime = document.getElementById('start-time').value;
                        const eDate = document.getElementById('end-date').value;
                        const eTime = document.getElementById('end-time').value;
                        
                        if(!sDate || !sTime || !eDate || !eTime) {
                            alert("Please select full start and end date/time.");
                            return;
                        }
                        
                        // Convert to timestamps
                        const startTs = new Date(`${sDate}T${sTime}`).getTime() / 1000;
                        
                        // Fix edge case: Pad end time with 59 seconds if only HH:MM is provided
                        let eTimeStr = eTime;
                        if(eTimeStr.length === 5) eTimeStr += ":59";
                        const endTs = new Date(`${eDate}T${eTimeStr}`).getTime() / 1000;
                        
                        if(endTs <= startTs) {
                            alert("End time must be after start time.");
                            return;
                        }
                        
                        document.getElementById('list').innerHTML = '<div style="padding:10px">Loading...</div>';
                        
                        const res = await fetch(`/api/screenshots?start=${startTs}&end=${endTs}`);
                        if(res.status === 401) window.location.href = '/login';
                        
                        items = await res.json();
                        document.getElementById('image-count').innerText = items.length;
                        
                        if(items.length === 0) {
                            document.getElementById('list').innerHTML = '<div style="padding:10px">No images found.</div>';
                            return;
                        }
                        
                        renderList();
                        // Default to latest (end of list)
                        select(items.length - 1);
                    }

                    function renderList() {
                        const list = document.getElementById('list');
                        let html = '';
                        items.forEach((item, idx) => {
                            const date = new Date(item.timestamp * 1000);
                            const timeStr = date.toLocaleTimeString();
                            html += `
                                <div class="event-item" onclick="select(${idx})" id="item-${idx}">
                                    <div>${timeStr}</div>
                                    <div style="font-size:0.8em; opacity:0.7">${item.window_title || 'Unknown'}</div>
                                </div>
                            `;
                        });
                        list.innerHTML = html;
                        
                        const range = document.getElementById('timeline');
                        range.max = items.length - 1;
                        // Value will be set in select()
                    }

                    function select(idx) {
                        if(idx < 0 || idx >= items.length) return;
                        currentIndex = idx;
                        
                        // Update List UI
                        document.querySelectorAll('.event-item').forEach(el => el.classList.remove('active'));
                        const el = document.getElementById(`item-${idx}`);
                        if(el) {
                            el.classList.add('active');
                            el.scrollIntoView({behavior: 'smooth', block: 'nearest'});
                        }
                        
                        // Update Preview
                        const item = items[idx];
                        const img = document.getElementById('preview');
                        const canvas = document.getElementById('mouse-canvas');
                        
                        // Load image and setup canvas
                        img.onload = () => {
                            canvas.width = img.width;
                            canvas.height = img.height;
                            canvas.style.width = img.clientWidth + 'px';
                            canvas.style.height = img.clientHeight + 'px';
                            drawMouseTrail(item.mouse_trail, canvas);
                        };
                        
                        const path = item.filename || item.filepath;
                        img.src = `/api/image?path=${encodeURIComponent(path)}`;
                        
                        // Update Keystrokes Panel
                        const keysDiv = document.getElementById('keys-content');
                        if(item.keys && item.keys.length > 0) {
                            keysDiv.innerHTML = item.keys.join(' ');
                        } else {
                            keysDiv.innerHTML = '<span style="color:#888; font-style:italic;">No keys logged.</span>';
                        }
                        
                        // Metadata Box (Window title only)
                        const meta = document.getElementById('metadata');
                        const date = new Date(item.timestamp * 1000);
                        meta.innerHTML = `
                            <strong>${date.toLocaleString()}</strong><br>
                            ${item.window_title || 'Unknown App'}
                        `;
                        meta.style.display = 'block';
                        
                        // Update Slider
                        document.getElementById('timeline').value = idx;
                    }
                    
                    function drawMouseTrail(pointsStrList, canvas) {
                        const ctx = canvas.getContext('2d');
                        ctx.clearRect(0, 0, canvas.width, canvas.height);
                        if(!pointsStrList || pointsStrList.length < 2) return;
                        
                        const thick = parseInt(document.getElementById('trail-thick').value) || 5;
                        const minOpac = parseInt(document.getElementById('trail-opac').value) || 50;
                        
                        // Parse "x,y" strings
                        const pts = pointsStrList.map(s => {
                            const p = s.split(',');
                            return {x: parseInt(p[0]), y: parseInt(p[1])};
                        });
                        
                        ctx.lineWidth = thick;
                        ctx.lineCap = 'round';
                        ctx.lineJoin = 'round';
                        
                        for(let i=0; i<pts.length-1; i++) {
                            ctx.beginPath();
                            ctx.moveTo(pts[i].x, pts[i].y);
                            ctx.lineTo(pts[i+1].x, pts[i+1].y);
                            
                            // Fade effect
                            const alpha = minOpac + ((255 - minOpac) * (i / pts.length));
                            ctx.strokeStyle = `rgba(0, 255, 0, ${alpha / 255})`;
                            ctx.stroke();
                        }
                        
                        // End dot
                        const last = pts[pts.length-1];
                        ctx.beginPath();
                        ctx.fillStyle = 'red';
                        ctx.arc(last.x, last.y, thick, 0, 2*Math.PI);
                        ctx.fill();
                    }

                    function next() {
                        if(currentIndex < items.length - 1) {
                            select(currentIndex + 1);
                        } else if (document.getElementById('loop-check').checked) {
                            select(0);
                        } else {
                            stopPlay();
                        }
                    }

                    function prev() {
                        if(currentIndex > 0) select(currentIndex - 1);
                    }

                    function seek(val) {
                        select(parseInt(val));
                    }

                    function togglePlay() {
                        if(isPlaying) stopPlay();
                        else startPlay();
                    }

                    function startPlay() {
                        if(items.length === 0) return;
                        isPlaying = true;
                        document.getElementById('play-btn').innerHTML = '&#10074;&#10074; Pause';
                        const fps = document.getElementById('fps-input').value;
                        const interval = 1000 / fps;
                        playInterval = setInterval(next, interval);
                    }

                    function stopPlay() {
                        isPlaying = false;
                        document.getElementById('play-btn').innerHTML = '&#9658; Play';
                        if(playInterval) clearInterval(playInterval);
                    }
                    
                    function exportVideo() {
                        if(items.length === 0) {
                            alert("Load some images first.");
                            return;
                        }
                        
                        const sDate = document.getElementById('start-date').value;
                        const sTime = document.getElementById('start-time').value;
                        const eDate = document.getElementById('end-date').value;
                        const eTime = document.getElementById('end-time').value;
                        const startTs = new Date(`${sDate}T${sTime}`).getTime() / 1000;
                        const endTs = new Date(`${eDate}T${eTime}`).getTime() / 1000;
                        const fps = document.getElementById('fps-input').value;
                        
                        const url = `/api/export_video?start=${startTs}&end=${endTs}&fps=${fps}`;
                        window.open(url, '_blank');
                    }
                </script>
            </body>
            </html>
            """, default_date=default_date, default_time_start=default_time_start, default_time_end=default_time_end, theme_css=self.THEME_CSS, theme_js=self.THEME_JS, trail_thickness=trail_thickness, trail_min_opacity=trail_min_opacity)

        @self.app.route("/summary")
        @self._login_required
        def summary():
            conn = self.db.get_connection()
            try:
                # Top 10 Apps (by activity count)
                top_apps = conn.execute("SELECT metadata, COUNT(*) as c FROM events WHERE type='window' GROUP BY metadata ORDER BY c DESC LIMIT 10").fetchall()
                
                # Fetch raw keys for processing combos
                raw_keys = conn.execute("SELECT timestamp, data FROM events WHERE type='key' ORDER BY timestamp ASC LIMIT 50000").fetchall()
                
                processed_keys = []
                pending_mods = []
                
                # Helper to clean key name
                def clean_key(k):
                    k = str(k)
                    if k == "Key.space" or k == "' '": return "Space"
                    k = k.replace("Key.", "").replace("'", "")
                    k = k.replace("_l", "").replace("_r", "") # Simplify Ctrl_l -> Ctrl
                    if k.strip() == "": return "Space" # Handle empty or whitespace
                    return k.title()

                for ts, k in raw_keys:
                    k_clean = clean_key(k)
                    
                    # Check for modifiers
                    if k_clean in ["Ctrl", "Alt", "Shift", "Cmd", "Win"]:
                        # Add to pending if not too old (keep for 2s)
                        # Filter out old mods first
                        pending_mods = [m for m in pending_mods if ts - m[0] < 2.0]
                        # Avoid duplicates in pending (e.g. holding Ctrl)
                        if not any(m[1] == k_clean for m in pending_mods):
                            pending_mods.append((ts, k_clean))
                    else:
                        # Normal key
                        # Filter out old mods
                        pending_mods = [m for m in pending_mods if ts - m[0] < 2.0]
                        
                        if pending_mods:
                            # Create combo
                            mods = sorted(list(set([m[1] for m in pending_mods]))) # Unique mods
                            combo = "+".join(mods) + "+" + k_clean
                            processed_keys.append({"ts": ts, "key": combo})
                            # Keep mods if they are held? No, usually one combo per press.
                            # But if I hold Ctrl and press C then V?
                            # For now, let's keep mods in pending? 
                            # No, typical behavior is to re-use mods.
                            # Let's NOT clear pending_mods, but maybe refresh their timestamps?
                            # Actually, if I don't clear, then Ctrl+C followed by V becomes Ctrl+V. This is correct.
                            # But Ctrl+C followed by Space (after release) -> Space.
                            # We need to know if Modifiers were RELEASED. We don't have release events here easily.
                            # So we rely on timeout (2s).
                            pass 
                        else:
                            processed_keys.append({"ts": ts, "key": k_clean})
                
                # Recent Keys (Last 100 from processed)
                recent_keys = sorted(processed_keys, key=lambda x: x['ts'], reverse=True)[:100]
                
                # Top 100 Keys (Count frequencies)
                from collections import Counter
                counts = Counter([x['key'] for x in processed_keys])
                top_keys = [{"data": k, "c": v} for k, v in counts.most_common(100)]
                
            finally:
                conn.close()
            
            def format_key(k):
                k = str(k).replace("Key.", "").replace("'", "")
                k = k.replace("_l", " Left").replace("_r", " Right")
                k = k.replace("cmd", "Windows").replace("ctrl", "Ctrl")
                k = k.replace("shift", "Shift").replace("alt", "Alt")
                return k.title() if len(k) > 1 else k

            return render_template_string("""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Summary</title>
                <style>
                    {{ theme_css|safe }}
                    body { padding: 20px; }
                    .container { max-width: 1200px; margin: 0 auto; }
                    .card { background: var(--card-bg); padding: 20px; border-radius: 8px; margin-bottom: 20px; }
                    nav a { margin-right: 15px; text-decoration: none; color: var(--link-color); }
                    h2 { border-bottom: 1px solid var(--border-color); padding-bottom: 10px; margin-top: 0; }
                    table { width: 100%; border-collapse: collapse; margin-top: 10px; }
                    th, td { text-align: left; padding: 8px; border-bottom: 1px solid var(--border-color); }
                    th { background: var(--bg-color); }
                    .key-badge { 
                        display: inline-block; 
                        padding: 4px 8px; 
                        background: var(--accent-color); 
                        color: white; 
                        border-radius: 4px; 
                        font-family: monospace; 
                        font-size: 0.9em;
                        margin: 2px;
                    }
                    .section-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
                    .scroll-box { max-height: 400px; overflow-y: auto; }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                <div class="container">
                    <h1>Summary</h1>
                    <div class="card">
                        <nav>
                            <a href="/">Home</a>
                            <a href="/timeline">Timeline</a>
                            <a href="/viewer">Viewer</a>
                            <a href="/heatmap">Heatmap</a>
                            <a href="/search">Search</a>
                            <a href="/export">Export</a>
                            <a href="/config">Configuration</a>
                        </nav>
                    </div>
                    
                    <div class="section-grid">
                        <div class="card">
                            <h2>Most Frequent Keys (Top 100)</h2>
                            <div class="scroll-box">
                                {% for row in top_keys %}
                                    <span class="key-badge" title="{{ row['c'] }} times">{{ row['data'] }} ({{ row['c'] }})</span>
                                {% endfor %}
                            </div>
                        </div>
                    </div>
                    
                    <div class="card">
                        <h2>Recent Keystrokes (Last 100)</h2>
                        <div class="scroll-box">
                            <table>
                                <tr><th>Time</th><th>Key</th></tr>
                                {% for row in recent_keys %}
                                <tr>
                                    <td>{{ row['ts'] | timestamp_to_time }}</td>
                                    <td><span class="key-badge">{{ row['key'] }}</span></td>
                                </tr>
                                {% endfor %}
                            </table>
                        </div>
                    </div>
                </div>
            </body>
            </html>
            """, theme_css=self.THEME_CSS, theme_js=self.THEME_JS, top_apps=top_apps, top_keys=top_keys, recent_keys=recent_keys)

        @self.app.route("/heatmap")
        @self._login_required
        def heatmap():
            limit = self.config.get("heatmap_limit", 5000)
            return render_template_string('''
            <!DOCTYPE html>
            <html>
            <head>
                <title>Heatmap</title>
                <style>
                    /* Force Dark Mode for Heatmap */
                    body { padding: 0; margin: 0; overflow: hidden; background: #000; color: #fff; display: flex; justify-content: center; align-items: center; height: 100vh; }
                    #controls { position: absolute; top: 10px; left: 10px; z-index: 100; background: rgba(0,0,0,0.7); padding: 10px; border-radius: 5px; color: white; }
                    input, button { padding: 5px; margin-right: 5px; background: #333; color: white; border: 1px solid #555; }
                    button { cursor: pointer; }
                    button:hover { background: #555; }
                    nav a { color: #aaf; margin-right: 10px; text-decoration: none; }
                </style>
            </head>
            <body>
                <div id="controls">
                    <nav>
                        <a href="/">&larr; Home</a>
                        <a href="/summary">Summary</a>
                    </nav>
                    <div style="margin-top:10px;">
                        Limit: <input type="number" id="limit-input" value="{{ limit }}" style="width:60px;" onchange="saveLimit()">
                        <button onclick="loadHeatmap()">Refresh</button>
                        <span id="point-count">0</span> points
                    </div>
                </div>
                <canvas id="heatmap"></canvas>
                <script>
                    async function saveLimit() {
                        const limit = document.getElementById('limit-input').value;
                        await fetch('/api/heatmap/config', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({ limit: parseInt(limit) })
                        });
                    }

                    async function loadHeatmap() {
                        const limit = document.getElementById('limit-input').value;
                        const res = await fetch('/api/heatmap?limit=' + limit);
                        const points = await res.json();
                        document.getElementById('point-count').innerText = points.length;
                        
                        const canvas = document.getElementById('heatmap');
                        const ctx = canvas.getContext('2d');
                        
                        // Set canvas size (HD default)
                        canvas.width = 1920;
                        canvas.height = 1080;
                        
                        // Scale to fit window while maintaining aspect ratio
                        const scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
                        canvas.style.width = (1920 * scale) + 'px';
                        canvas.style.height = (1080 * scale) + 'px';
                        
                        // Clear
                        ctx.clearRect(0, 0, canvas.width, canvas.height);

                        // Draw points - Always Dark Mode Style
                        ctx.fillStyle = 'rgba(255, 50, 50, 0.1)';
                        
                        points.forEach(p => {
                            ctx.beginPath();
                            ctx.arc(p[0], p[1], 5, 0, 2 * Math.PI);
                            ctx.fill();
                        });
                    }
                    loadHeatmap();
                    window.addEventListener('resize', loadHeatmap);
                </script>
            </body>
            </html>
            ''', limit=limit, theme_css=self.THEME_CSS, theme_js=self.THEME_JS)

        @self.app.route("/api/heatmap/config", methods=["POST"])
        @self._login_required
        def api_heatmap_config():
            data = request.json
            if "limit" in data:
                self.config.set("heatmap_limit", int(data["limit"]))
            return jsonify({"success": True})

        @self.app.route("/api/timeline")
        @self._login_required
        def api_timeline():
            conn = self.db.get_connection()
            # Get window events from last 24h
            now = datetime.now().timestamp()
            yesterday = now - 86400
            rows = conn.execute("SELECT timestamp, metadata FROM events WHERE type='window' AND timestamp > ? ORDER BY timestamp ASC", (yesterday,)).fetchall()
            conn.close()
            
            blocks = []
            if not rows: return jsonify([])
            
            current_app = rows[0][1]
            start_time = rows[0][0]
            
            for i in range(1, len(rows)):
                ts, app = rows[i]
                if app != current_app:
                    blocks.append({"app": current_app, "start": start_time, "end": ts})
                    current_app = app
                    start_time = ts
            
            # Add last block
            blocks.append({"app": current_app, "start": start_time, "end": rows[-1][0]})
            
            return jsonify(blocks)

        @self.app.route("/api/latest_timestamp")
        @self._login_required
        def api_latest_timestamp():
            conn = self.db.get_connection()
            res = conn.execute("SELECT MAX(timestamp) FROM screenshots").fetchone()
            conn.close()
            return jsonify({"timestamp": res[0] or 0})

        @self.app.route("/api/stats")
        @self._login_required
        def api_stats():
            conn = self.db.get_connection()
            total_keys = conn.execute("SELECT COUNT(*) FROM events WHERE type='key'").fetchone()[0]
            total_mouse = conn.execute("SELECT COUNT(*) FROM events WHERE type='mouse'").fetchone()[0]
            total_screenshots = conn.execute("SELECT COUNT(*) FROM screenshots").fetchone()[0]
            
            top_apps = conn.execute('''
                SELECT metadata, COUNT(*) as cnt 
                FROM events 
                WHERE type='window' 
                GROUP BY metadata 
                ORDER BY cnt DESC 
                LIMIT 10
            ''').fetchall()
            
            top_keys = conn.execute('''
                SELECT data, COUNT(*) as cnt 
                FROM events 
                WHERE type='key' 
                GROUP BY data 
                ORDER BY cnt DESC 
                LIMIT 10
            ''').fetchall()
            conn.close()
            
            # Clean up key names (e.g. 'Key.space' -> 'Space', "'a'" -> "a")
            def clean_key(k):
                if not k: return ""
                k = k.replace("Key.", "").replace("'", "")
                return k.title()

            return jsonify({
                "total_keys": total_keys,
                "total_mouse": total_mouse,
                "total_screenshots": total_screenshots,
                "top_apps": [[r[0], r[1]] for r in top_apps if r[0]],
                "top_keys": [[clean_key(r[0]), r[1]] for r in top_keys if r[0]]
            })

        @self.app.route("/api/image")
        @self._login_required
        def api_image():
            """
            Serve an image file from the filesystem.
            
            Query Params:
                path (str): The absolute path to the image file.
            
            Returns:
                File content if found, else 404 or 500 error.
            """
            # Get the path parameter from the URL query string
            path = request.args.get("path")
            
            if not path:
                logging.error("API Image: No path provided")
                return "No path provided", 400
                
            # Decode the URL-encoded path (e.g., %20 -> space)
            # This is crucial because browsers URL-encode paths in src attributes
            from urllib.parse import unquote
            decoded_path = unquote(path)
            
            # Security Check: Ensure we are only serving files from allowed directories
            # For now, we trust the authenticated user, but in a multi-user env, 
            # we should check if path starts with base_folder.
            
            if not os.path.exists(decoded_path):
                logging.error(f"API Image: File not found at {decoded_path}")
                return "File not found", 404
                
            try:
                # Log the attempt for debugging
                # logging.debug(f"Serving image: {decoded_path}")
                
                # Send the file to the client
                # mimetype is guessed from extension
                return send_file(decoded_path)
            except Exception as e:
                logging.error(f"API Image Error serving {decoded_path}: {e}")
                return f"Error serving image: {e}", 500

        @self.app.route("/api/shutdown", methods=["POST"])
        @self._login_required
        def api_shutdown():
            logging.info("Shutdown requested via Web UI.")
            if self.capture: self.capture.stop()
            if self.ocr: self.ocr.stop_indexing()
            os._exit(0)
            return jsonify({"success": True})

        @self.app.route("/api/suspend", methods=["POST"])
        @self._login_required
        def api_suspend():
            data = request.json
            mins = data.get("minutes", 10)
            if self.capture:
                self.capture.suspend(mins * 60)
            return jsonify({"success": True})

        @self.app.route("/api/screenshots")
        @self._login_required
        def api_screenshots():
            start = request.args.get("start")
            end = request.args.get("end")
            
            conn = self.db.get_connection()
            conn.row_factory = sqlite3.Row
            try:
                if start and end:
                    # Filter by range
                    rows = conn.execute("SELECT * FROM screenshots WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp ASC", (start, end)).fetchall()
                else:
                    # Default to recent 100
                    rows = conn.execute("SELECT * FROM screenshots ORDER BY timestamp DESC LIMIT 100").fetchall()
                    rows.reverse() # Sort ASC for playback
                
                # Fetch keys and mouse trails for each screenshot interval
                results = []
                for i, row in enumerate(rows):
                    item = dict(row)
                    ts = item['timestamp']
                    # Define interval: from this screenshot to the next (or +10s if last)
                    next_ts = rows[i+1]['timestamp'] if i < len(rows)-1 else ts + 10
                    
                    # Fetch keys
                    keys = conn.execute("SELECT data FROM events WHERE type='key' AND timestamp >= ? AND timestamp < ?", (ts, next_ts)).fetchall()
                    item['keys'] = [k[0] for k in keys]
                    
                    # Fetch mouse trails
                    mouse = conn.execute("SELECT data FROM events WHERE type='mouse' AND timestamp >= ? AND timestamp < ?", (ts, next_ts)).fetchall()
                    # data is "x,y" string
                    item['mouse_trail'] = [m[0] for m in mouse]
                    
                    results.append(item)
                    
                return jsonify(results)
            finally:
                conn.close()

        @self.app.route("/api/export_video")
        @self._login_required
        def api_export_video():
            start = request.args.get("start")
            end = request.args.get("end")
            fps = request.args.get("fps", default=10, type=int)
            
            if not start or not end: return "Start and End timestamps required", 400
            
            conn = self.db.get_connection()
            try:
                rows = conn.execute("SELECT filepath FROM screenshots WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp ASC", (start, end)).fetchall()
            finally:
                conn.close()
                
            if not rows: return "No images found in range", 404
            
            # Check for OpenCV
            try:
                import cv2
            except ImportError:
                return "OpenCV (cv2) not installed on server", 501
                
            import tempfile
            
            # Create temp file
            fd, temp_path = tempfile.mkstemp(suffix=".mp4")
            os.close(fd)
            
            try:
                first_img = cv2.imread(rows[0][0])
                if first_img is None: return "Failed to read first image", 500
                
                h, w, _ = first_img.shape
                fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                out = cv2.VideoWriter(temp_path, fourcc, fps, (w, h))
                
                for row in rows:
                    img_path = row[0]
                    if os.path.exists(img_path):
                        frame = cv2.imread(img_path)
                        if frame is not None:
                            if frame.shape[0] != h or frame.shape[1] != w:
                                frame = cv2.resize(frame, (w, h))
                            out.write(frame)
                            
                out.release()
                
                return send_file(temp_path, as_attachment=True, download_name="replay.mp4")
                
            except Exception as e:
                logging.error(f"Video Export Error: {e}")
                return f"Export failed: {e}", 500
        @self.app.route("/api/heatmap")
        @self._login_required
        def api_heatmap():
            '''
            Return heatmap data (mouse coordinates).
            
            Query Params:
                app (str): Optional app name to filter by.
                limit (int): Max number of points to return (default 5000).
            '''
            app_filter = request.args.get("app")
            limit = request.args.get("limit", default=5000, type=int)
            conn = self.db.get_connection()
            
            query = "SELECT data FROM events WHERE type='mouse'"
            params = []
            
            if app_filter:
                # Filter by window events that match the app
                # This is tricky because mouse events don't have app info directly.
                # We need to join or use a subquery based on time ranges.
                # A simpler approx: Filter by time ranges where app was active.
                # But for now, let's try a subquery approach if possible, or just accept that 
                # strictly linking every mouse move to an app is hard without a join.
                # Given the schema, 'events' table has (timestamp, type, data, metadata).
                # For 'window' events: metadata=process_name, data=window_title.
                # For 'mouse' events: data=x,y.
                
                # We can find time ranges for the app:
                # This is expensive. Let's try to limit to recent activity or use a smarter query.
                # SQLite doesn't support "LATERAL JOIN" easily.
                
                # Alternative: The user just wants to see "Application" heatmap. 
                # Maybe we can just filter by the 'window' events? No, those don't have coords.
                
                # Let's use a CTE to get ranges? Too complex for this embedded DB maybe.
                # Let's try a correlated subquery or just fetch all window events and filter in python (slow).
                
                # OPTIMIZATION: Since we only fetch 10000 points, maybe we can fetch window events too?
                pass

            # Revised Strategy for V9:
            # We can't easily filter mouse points by app without a heavy query.
            # However, we can approximate:
            # SELECT m.data FROM events m
            # WHERE m.type='mouse' 
            # AND (SELECT metadata FROM events w WHERE w.type='window' AND w.timestamp <= m.timestamp ORDER BY w.timestamp DESC LIMIT 1) = ?
            
            if app_filter:
                query = '''
                    SELECT m.data 
                    FROM events m
                    WHERE m.type='mouse'
                    AND (
                        SELECT w.metadata 
                        FROM events w 
                        WHERE w.type='window' 
                        AND w.timestamp <= m.timestamp 
                        ORDER BY w.timestamp DESC 
                        LIMIT 1
                    ) = ?
                '''
                params.append(app_filter)
            
            # Limit to user specified limit
            rows = conn.execute(query + f" ORDER BY timestamp DESC LIMIT {limit}", params).fetchall()
            conn.close()
            
            points = []
            for r in rows:
                try:
                    x, y = map(float, r[0].split(','))
                    points.append((x, y))
                except: pass
            
            return jsonify(points)

        @self.app.route("/api/export")
        @self._login_required
        def api_export():
            start_date = request.args.get("start_date")
            end_date = request.args.get("end_date")
            include_db = request.args.get("include_db") == "on"
            
            if not start_date or not end_date: return "Start and End date required", 400
            
            base_folder = self.config.get("base_folder")
            
            import shutil
            import tempfile
            from datetime import datetime, timedelta
            
            # Create temp dir for zip
            tmp_dir = tempfile.mkdtemp()
            export_name = f"export_{start_date}_to_{end_date}"
            export_path = os.path.join(tmp_dir, export_name)
            os.makedirs(export_path, exist_ok=True)
            
            try:
                # Iterate dates
                start = datetime.strptime(start_date, "%Y-%m-%d")
                end = datetime.strptime(end_date, "%Y-%m-%d")
                
                current = start
                found_data = False
                
                while current <= end:
                    date_str = current.strftime("%Y-%m-%d")
                    source_dir = os.path.join(base_folder, date_str)
                    if os.path.exists(source_dir):
                        shutil.copytree(source_dir, os.path.join(export_path, date_str))
                        found_data = True
                    current += timedelta(days=1)
                
                if include_db:
                    # Fix: Use the actual DB path from the manager
                    db_path = self.db.db_path
                    
                    # Fix: Handle file locking by using sqlite3 backup API
                    # This is the most reliable way to copy a live SQLite database
                    if os.path.exists(db_path):
                        try:
                            import sqlite3
                            # Connect to the source database (read-only mode helps but backup handles locks)
                            src = sqlite3.connect(db_path)
                            # Connect to the destination database
                            dst = sqlite3.connect(os.path.join(export_path, "logger.db"))
                            
                            # Perform the backup
                            with dst:
                                src.backup(dst)
                            
                            # Close connections
                            dst.close()
                            src.close()
                            logging.info("Database backup completed successfully.")
                            
                        except Exception as e:
                            # Fallback to shutil.copy2 if backup fails (though unlikely for lock reasons)
                            logging.error(f"SQLite Backup failed: {e}. Trying raw copy...")
                            try:
                                shutil.copy2(db_path, os.path.join(export_path, "logger.db"))
                            except Exception as e2:
                                logging.error(f"Raw DB Copy failed: {e2}")
                
                if not found_data and not include_db:
                    return "No data found for selected range", 404
                    
                # Zip it
                archive_name = os.path.join(tmp_dir, export_name)
                shutil.make_archive(archive_name, 'zip', export_path)
                
                return send_file(archive_name + ".zip", as_attachment=True)
                
            except Exception as e:
                logging.error(f"Export failed: {e}")
                return str(e), 500

        @self.app.route("/export")
        @self._login_required
        def export_page():
            return render_template_string('''
            <!DOCTYPE html>
            <html>
            <head>
                <title>Export Data</title>
                <style>
                    {{ theme_css|safe }}
                    body { padding: 20px; }
                    .container { max-width: 800px; margin: 0 auto; }
                    .card { background: var(--card-bg); padding: 20px; border-radius: 8px; margin-bottom: 20px; }
                    .form-group { margin-bottom: 15px; }
                    label { display: block; margin-bottom: 5px; font-weight: bold; }
                    input { width: 100%; padding: 8px; background: var(--input-bg); color: var(--text-color); border: 1px solid var(--input-border); border-radius: 4px; }
                    button { background: var(--accent-color); color: white; border: none; padding: 10px 20px; border-radius: 4px; cursor: pointer; }
                    button:hover { opacity: 0.9; }
                    nav a { margin-right: 15px; text-decoration: none; color: var(--link-color); }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                <div class="container">
                    <h1>Export Data</h1>
                    <div class="card">
                        <nav>
                            <a href="/">Home</a>
                            <a href="/timeline">Timeline</a>
                            <a href="/viewer">Viewer</a>
                            <a href="/summary">Summary</a>
                            <a href="/heatmap">Heatmap</a>
                            <a href="/search">Search</a>
                            <a href="/config">Configuration</a>
                        </nav>
                    </div>
                    <div class="card">
                        <p>Download a ZIP backup of your data for a specific date range.</p>
                        <form action="/api/export" method="get">
                            <div class="form-group">
                                <label>Start Date</label>
                                <input type="date" name="start_date" required>
                            </div>
                            <div class="form-group">
                                <label>End Date</label>
                                <input type="date" name="end_date" required>
                            </div>
                            <div class="form-group">
                                <label>
                                    <input type="checkbox" name="include_db" style="width:auto;"> Include Database (logger.db)
                                </label>
                            </div>
                            <button type="submit">Download ZIP</button>
                        </form>
                    </div>
                </div>
                <script>
                    // Set default dates (today)
                    const today = new Date().toISOString().split('T')[0];
                    document.querySelector('input[name="start_date"]').value = today;
                    document.querySelector('input[name="end_date"]').value = today;
                </script>
            </body>
            </html>
            ''', theme_css=self.THEME_CSS, theme_js=self.THEME_JS)

        @self.app.route("/search")
        @self._login_required
        def search():
            return render_template_string('''
            <!DOCTYPE html>
            <html>
            <head>
                <title>Search</title>
                <style>
                    {{ theme_css|safe }}
                    body { padding: 20px; }
                    .container { max-width: 800px; margin: 0 auto; }
                    .card { background: var(--card-bg); padding: 20px; border-radius: 8px; margin-bottom: 20px; }
                    input { padding: 10px; font-size: 1.1em; background: var(--input-bg); color: var(--text-color); border: 1px solid var(--input-border); border-radius: 4px; }
                    input[type=text] { width: 100%; box-sizing: border-box; }
                    .result-item { padding: 10px; border-bottom: 1px solid var(--border-color); cursor: pointer; }
                    .result-item:hover { background: var(--hover-bg); }
                    .result-text { font-weight: bold; }
                    .result-meta { font-size: 0.85em; opacity: 0.7; }
                    nav a { margin-right: 15px; text-decoration: none; color: var(--link-color); }
                    .ocr-status { margin-top: 10px; font-size: 0.9em; color: #888; display: flex; justify-content: space-between; align-items: center; }
                    button { background: var(--accent-color); color: white; border: none; padding: 8px 16px; border-radius: 4px; cursor: pointer; }
                    button:disabled { opacity: 0.5; cursor: not-allowed; }
                    .history-item { display: inline-block; background: var(--input-bg); padding: 4px 8px; border-radius: 12px; margin: 4px; cursor: pointer; font-size: 0.9em; border: 1px solid var(--border-color); }
                    .history-item:hover { background: var(--hover-bg); }
                    .stats { margin-top: 10px; font-size: 0.9em; color: #888; }
                    .filters { display: flex; gap: 10px; margin-bottom: 15px; align-items: center; }
                    .pagination { margin-top: 20px; display: flex; justify-content: center; gap: 10px; align-items: center; }
                </style>
            </head>
            <body>
                {{ theme_js|safe }}
                <div class="container">
                    <h1>Search</h1>
                    <div class="card">
                        <nav>
                            <a href="/">Home</a>
                            <a href="/timeline">Timeline</a>
                            <a href="/viewer">Viewer</a>
                            <a href="/summary">Summary</a>
                            <a href="/heatmap">Heatmap</a>
                            <a href="/config">Configuration</a>
                        </nav>
                    </div>
                    
                    <div class="card">
                        <h3>OCR Status</h3>
                        <div class="ocr-status">
                            <span id="status-text">Checking...</span>
                            <span id="index-count" style="font-size: 0.9em; color: #888; margin-left: 10px;"></span>
                            <button id="index-btn" onclick="startIndexing()">Start Indexing</button>
                        </div>
                        <div style="margin-top: 10px; background: #333; height: 5px; border-radius: 3px; overflow: hidden;">
                            <div id="progress-bar" style="width: 0%; height: 100%; background: #4caf50; transition: width 0.5s;"></div>
                        </div>
                        <div style="margin-top: 15px; border-top: 1px solid var(--border-color); padding-top: 10px;">
                            <label style="display: flex; align-items: center; cursor: pointer;">
                                <input type="checkbox" id="realtime-ocr-check" onchange="toggleRealtimeOCR(this.checked)" style="width: auto; margin-right: 10px;">
                                <span>Enable "OCR As You Go" (Real-time Indexing)</span>
                            </label>
                        </div>
                    </div>

                    <div class="card">
                        <div class="filters">
                            <input type="date" id="start-date">
                            <span>to</span>
                            <input type="date" id="end-date">
                        </div>
                        <input type="text" id="search-input" placeholder="Search text in screenshots..." onkeyup="doSearch(false, 1)">
                        
                        <div style="margin-top: 10px;">
                            <strong>Recent Searches:</strong>
                            <span id="history-list"></span>
                            <button onclick="clearHistory()" style="padding: 2px 6px; font-size: 0.8em; margin-left: 10px; background: #555;">Clear</button>
                        </div>

                        <div id="search-stats" class="stats"></div>
                        <div id="results" style="margin-top: 20px;"></div>
                        
                        <div class="pagination" id="pagination" style="display:none">
                            <button onclick="changePage(-1)">Previous</button>
                            <span id="page-info">Page 1 of 1</span>
                            <button onclick="changePage(1)">Next</button>
                        </div>
                    </div>
                </div>
                <script>
                    let timeout = null;
                    let currentPage = 1;
                    let totalPages = 1;
                    
                    // Load History from LocalStorage
                    let history = JSON.parse(localStorage.getItem('search_history') || '[]');
                    
                    function renderHistory() {
                        const div = document.getElementById('history-list');
                        div.innerHTML = '';
                        history.forEach(q => {
                            const span = document.createElement('span');
                            span.className = 'history-item';
                            span.innerText = q;
                            span.onclick = () => {
                                document.getElementById('search-input').value = q;
                                doSearch(true, 1);
                            };
                            div.appendChild(span);
                        });
                    }
                    
                    function addToHistory(q) {
                        if(!q || history.includes(q)) return;
                        history.unshift(q);
                        if(history.length > 10) history.pop();
                        localStorage.setItem('search_history', JSON.stringify(history));
                        renderHistory();
                    }
                    
                    function clearHistory() {
                        history = [];
                        localStorage.removeItem('search_history');
                        renderHistory();
                    }

                    async function updateStatus() {
                        const res = await fetch('/api/ocr/status');
                        const data = await res.json();
                        const btn = document.getElementById('index-btn');
                        const txt = document.getElementById('status-text');
                        const bar = document.getElementById('progress-bar');
                        
                        // Update Realtime Checkbox
                        const chk = document.getElementById('realtime-ocr-check');
                        if (chk && data.realtime_enabled !== undefined) {
                            chk.checked = data.realtime_enabled;
                        }

                        if (data.status === 'Indexing') {
                            txt.innerText = `Indexing Batch: ${data.batch_current} / ${data.batch_total}`;
                            document.getElementById('index-count').innerText = `(Total Indexed: ${data.total_indexed} / ${data.total_screenshots})`;
                            btn.disabled = true;
                            btn.innerText = 'Indexing...';
                            const pct = (data.batch_current / data.batch_total) * 100;
                            bar.style.width = pct + '%';
                        } else {
                            txt.innerText = `Status: ${data.status}`;
                            document.getElementById('index-count').innerText = `(Total Indexed: ${data.total_indexed} / ${data.total_screenshots})`;
                            btn.disabled = false;
                            btn.innerText = 'Start Indexing';
                            bar.style.width = '0%';
                        }
                    }
                    
                    async function startIndexing() {
                        const btn = document.getElementById('index-btn');
                        btn.disabled = true;
                        btn.innerText = 'Starting...';
                        await fetch('/api/ocr/index', { method: 'POST' });
                        updateStatus();
                    }
                    
                    async function toggleRealtimeOCR(enabled) {
                        await fetch('/api/ocr/config', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({ realtime: enabled })
                        });
                    }
                    
                    setInterval(updateStatus, 2000);
                    updateStatus();
                    renderHistory();

                    function changePage(delta) {
                        const newPage = currentPage + delta;
                        if(newPage >= 1 && newPage <= totalPages) {
                            doSearch(true, newPage);
                        }
                    }

                    function doSearch(immediate=false, page=1) {
                        clearTimeout(timeout);
                        const run = async () => {
                            const q = document.getElementById('search-input').value;
                            if (q.length < 3) return;
                            
                            // Date Range
                            const sDate = document.getElementById('start-date').value;
                            const eDate = document.getElementById('end-date').value;
                            let dateQuery = '';
                            if(sDate && eDate) {
                                const startTs = new Date(sDate).getTime() / 1000;
                                const endTs = new Date(eDate).getTime() / 1000 + 86399; // End of day
                                dateQuery = `&start=${startTs}&end=${endTs}`;
                            }
                            
                            const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&page=${page}${dateQuery}`);
                            const data = await res.json();
                            
                            // Update stats
                            const stats = document.getElementById('search-stats');
                            stats.innerText = `Found ${data.total} results in ${data.time} seconds.`;
                            
                            // Update History
                            addToHistory(q);

                            const div = document.getElementById('results');
                            div.innerHTML = '';
                            
                            if (data.results.length === 0) {
                                div.innerHTML = 'No results found';
                                document.getElementById('pagination').style.display = 'none';
                                return;
                            }
                            
                            data.results.forEach(item => {
                                const el = document.createElement('div');
                                el.className = 'result-item';
                                el.onclick = () => window.location.href = '/viewer?ts=' + item.timestamp;
                                el.innerHTML = `
                                    <div class="result-text">${item.text}</div>
                                    <div class="result-meta">
                                        ${new Date(item.timestamp * 1000).toLocaleString()} - ${item.window_title}
                                    </div>
                                `;
                                div.appendChild(el);
                            });
                            
                            // Update Pagination
                            currentPage = data.page;
                            totalPages = data.pages;
                            document.getElementById('page-info').innerText = `Page ${currentPage} of ${totalPages}`;
                            document.getElementById('pagination').style.display = totalPages > 1 ? 'flex' : 'none';
                        };
                        
                        if(immediate) run();
                        else timeout = setTimeout(run, 500);
                    }
                </script>
            </body>
            </html>
            ''', theme_css=self.THEME_CSS, theme_js=self.THEME_JS)

        @self.app.route("/api/search")
        @self._login_required
        def api_search():
            q = request.args.get("q")
            page = request.args.get("page", 1, type=int)
            per_page = request.args.get("per_page", 20, type=int)
            start_date = request.args.get("start", type=float)
            end_date = request.args.get("end", type=float)
            
            if not q or not self.ocr: return jsonify({"results": [], "time": 0, "count": 0, "total": 0, "page": page, "pages": 0})
            
            start_time = datetime.now()
            
            # Perform search (OCR Manager needs update to support pagination/date, or we filter here)
            # For now, we'll filter here since OCR search returns all matches
            all_results = self.ocr.search(q)
            
            # Filter by Date
            if start_date and end_date:
                all_results = [r for r in all_results if start_date <= r['timestamp'] <= end_date]
            
            total_count = len(all_results)
            total_pages = (total_count + per_page - 1) // per_page
            
            # Pagination
            start_idx = (page - 1) * per_page
            end_idx = start_idx + per_page
            paginated_results = all_results[start_idx:end_idx]
            
            duration = (datetime.now() - start_time).total_seconds()
            
            return jsonify({
                "results": paginated_results,
                "time": round(duration, 3),
                "count": len(paginated_results),
                "total": total_count,
                "page": page,
                "pages": total_pages
            })

        @self.app.route("/api/ocr/index", methods=["POST"])
        @self._login_required
        def api_ocr_index():
            if not self.ocr: return "OCR not available", 400
            return self.ocr.start_indexing()

        @self.app.route("/api/mouse_trail")
        @self._login_required
        def api_mouse_trail():
            ts = request.args.get("ts", type=float)
            duration = request.args.get("duration", default=2, type=float)
            if not ts: return jsonify([])
            return jsonify(self.db.get_mouse_trail(ts, duration))

        @self.app.route("/api/ocr/status")
        @self._login_required
        def api_ocr_status():
            if not self.ocr: return jsonify({"status": "Disabled", "current": 0, "total": 0})
            status = self.ocr.get_status()
            # Inject config status
            status["realtime_enabled"] = self.config.get("ocr_realtime", False)
            return jsonify(status)

        @self.app.route("/api/ocr/config", methods=["POST"])
        @self._login_required
        def api_ocr_config():
            data = request.json
            if "realtime" in data:
                self.config.set("ocr_realtime", bool(data["realtime"]))
                logging.info(f"OCR Realtime set to: {data['realtime']}")
            return jsonify({"success": True})

    def run(self):
        self.app.run(
            host=self.config.get("webui_host", "127.0.0.1"),
            port=self.config.get("webui_port", 5000),
            use_reloader=False
        )
