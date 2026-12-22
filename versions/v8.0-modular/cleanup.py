import os
import json
import sqlite3
import shutil

CONFIG_FILE = 'config.json'
LOG_FILE = 'app.log'

def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, 'r') as f:
            return json.load(f)
    return {}

def cleanup():
    print("Starting Cleanup...")
    config = load_config()
    base_folder = config.get('base_folder')

    if not base_folder:
        print("Config file not found or base_folder not set.")
        # Try to guess or ask? For automation, let's assume A:/WSL if user mentioned it, 
        # but better to ask or just skip if not found.
        try:
            base_folder = input("Enter base folder path to clean (e.g., A:/WSL) [Press Enter to skip image cleanup]: ").strip()
        except EOFError:
            base_folder = ""

    if base_folder and os.path.exists(base_folder):
        db_path = os.path.join(base_folder, 'database.db')
        
        # 1. Delete images referenced in DB
        if os.path.exists(db_path):
            print(f"Connecting to database at {db_path}...")
            try:
                conn = sqlite3.connect(db_path)
                cursor = conn.cursor()
                
                # Get all screenshots
                cursor.execute("SELECT filename FROM screenshots")
                rows = cursor.fetchall()
                
                print(f"Found {len(rows)} screenshots in database.")
                
                deleted_count = 0
                for row in rows:
                    filename = row[0]
                    # Filename is usually absolute path
                    if os.path.exists(filename):
                        try:
                            os.remove(filename)
                            deleted_count += 1
                        except Exception as e:
                            print(f"Failed to delete {filename}: {e}")
                    else:
                        # Try relative to base_folder just in case
                        rel_path = os.path.join(base_folder, filename)
                        if os.path.exists(rel_path):
                            try:
                                os.remove(rel_path)
                                deleted_count += 1
                            except Exception as e:
                                print(f"Failed to delete {rel_path}: {e}")
                
                print(f"Deleted {deleted_count} image files.")
                conn.close()
                
                # 2. Delete Database
                try:
                    os.remove(db_path)
                    print("Deleted database.db")
                except Exception as e:
                    print(f"Failed to delete database.db: {e}")
                    
            except Exception as e:
                print(f"Database error: {e}")
        else:
            print("No database found in base folder.")
    else:
        if base_folder:
            print(f"Base folder '{base_folder}' does not exist.")
        else:
            print("Skipping image/DB cleanup (no base folder provided).")

    # 3. Delete Log
    if os.path.exists(LOG_FILE):
        try:
            os.remove(LOG_FILE)
            print(f"Deleted {LOG_FILE}")
        except Exception as e:
            print(f"Failed to delete log file: {e}")
    else:
        print(f"{LOG_FILE} not found.")

    # 4. Delete Config
    if os.path.exists(CONFIG_FILE):
        try:
            os.remove(CONFIG_FILE)
            print(f"Deleted {CONFIG_FILE}")
        except Exception as e:
            print(f"Failed to delete config file: {e}")
    else:
        print(f"{CONFIG_FILE} not found.")

    # 5. Delete Test Folder
    test_folder = 'test'
    if os.path.exists(test_folder):
        try:
            shutil.rmtree(test_folder)
            print(f"Deleted {test_folder} folder")
        except Exception as e:
            print(f"Failed to delete test folder: {e}")

    print("Cleanup complete.")

if __name__ == "__main__":
    cleanup()
