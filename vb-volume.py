import voicemeeterlib
import keyboard
import pystray
from PIL import Image, ImageDraw
import threading
import time
import sys
import os
import json
import configparser

KIND_ID = 'banana'
STRIP_INDEX = 3

# Numpad scan codes (Windows). Dedicated arrow keys reuse these codes
# (e.g. Right Arrow == Numpad 6) and must be filtered with is_keypad.
NUMPAD_SCAN_CODES = {
    82: '0',  # Numpad 0
    79: '1',  # Numpad 1
    80: '2',  # Numpad 2
    81: '3',  # Numpad 3
    75: '4',  # Numpad 4
    76: '5',  # Numpad 5
    77: '6',  # Numpad 6
    71: '7',  # Numpad 7
    72: '8',  # Numpad 8
    73: '9',  # Numpad 9
}

DEFAULT_HOTKEYS = {
    'toggle_mute': 'alt+numpad0',
    'toggle_a1': 'alt+numpad1',
    'toggle_a2': 'alt+numpad2',
    'gain_down': 'alt+numpad3',
    'gain_up': 'alt+numpad6',
}

HOTKEYS_INI_TEMPLATE = """# VoiceMeeter Controller - keyboard shortcuts
# Read once at startup. Restart the program after you edit this file.
#
# Format:  action = modifiers+key
# Example: gain_up = alt+numpad6
#
# How to write a shortcut
# -----------------------
# Join keys with +  (spaces are optional)
#
# Modifiers:  alt   ctrl   shift   win
#
# Keys:
#   numpad0 ... numpad9     numpad only — does NOT match arrow keys
#   right left up down      dedicated arrow keys — does NOT match numpad
#   pageup pagedown home end insert delete
#   a-z   0-9   f1-f12   space   enter   tab   backspace
#
# Disable an action:   gain_up = none
#
# Examples:
#   alt+numpad6
#   alt+right
#   ctrl+shift+up
#   ctrl+alt+pageup
#
# If this file sits next to vb-volume.exe / vb-volume.py it is used first.
# Otherwise it lives in:  %USERPROFILE%\\.voicemeeter-controller\\hotkeys.ini

[hotkeys]
toggle_mute = alt+numpad0
toggle_a1   = alt+numpad1
toggle_a2   = alt+numpad2
gain_down   = alt+numpad3
gain_up     = alt+numpad6
"""

MODIFIER_NAMES = ('alt', 'ctrl', 'shift', 'win')
DISABLED_HOTKEY_VALUES = {'', 'none', 'off', 'disabled'}

# Aliases after spaces are stripped: "numpad 6" -> "numpad6", "page up" -> "pageup"
NUMPAD_KEY_ALIASES = {}
for _digit in '0123456789':
    NUMPAD_KEY_ALIASES[f'numpad{_digit}'] = _digit
    NUMPAD_KEY_ALIASES[f'num{_digit}'] = _digit
    NUMPAD_KEY_ALIASES[f'kp{_digit}'] = _digit

NAMED_KEY_ALIASES = {
    'rightarrow': 'right',
    'leftarrow': 'left',
    'uparrow': 'up',
    'downarrow': 'down',
    'pgup': 'pageup',
    'pgdn': 'pagedown',
    'pgdown': 'pagedown',
    'esc': 'esc',
    'escape': 'esc',
    'return': 'enter',
    'windows': 'win',
}


def resource_path(relative_path):
    """Get absolute path to resource, works for dev and for PyInstaller"""
    try:
        # PyInstaller creates a temp folder and stores path in _MEIPASS
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, relative_path)


def get_settings_dir():
    """User directory for persistent settings and hotkey config"""
    settings_dir = os.path.join(os.path.expanduser("~"), ".voicemeeter-controller")
    if not os.path.exists(settings_dir):
        os.makedirs(settings_dir)
    return settings_dir


def get_settings_path():
    """Get path for settings file in user directory"""
    return os.path.join(get_settings_dir(), "settings.json")


def get_app_dir():
    """Directory of the exe (frozen) or this script (dev). Not the PyInstaller temp folder."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.abspath(os.path.dirname(__file__))


def get_hotkeys_path():
    """Prefer hotkeys.ini next to the program; otherwise the user settings folder."""
    local_path = os.path.join(get_app_dir(), "hotkeys.ini")
    if os.path.exists(local_path):
        return local_path
    return os.path.join(get_settings_dir(), "hotkeys.ini")


def normalize_key_token(token):
    """Lowercase a key name and strip spaces: 'Page Up' -> 'pageup'."""
    return ''.join(token.lower().split())


def _modifier_is_pressed(name):
    """Safe is_pressed check; unknown names must not break every hotkey."""
    aliases = {
        'alt': ('alt',),
        'ctrl': ('ctrl', 'control'),
        'shift': ('shift',),
        'win': ('windows', 'left windows', 'right windows'),
    }
    for alias in aliases.get(name, (name,)):
        try:
            if keyboard.is_pressed(alias):
                return True
        except Exception:
            continue
    return False


def parse_hotkey_string(hotkey_string):
    """Parse 'alt+numpad6' into (modifiers set, key token) or None if disabled/invalid."""
    parts = [normalize_key_token(part) for part in hotkey_string.split('+') if part.strip()]
    if not parts:
        return None

    joined = ''.join(parts)
    if joined in DISABLED_HOTKEY_VALUES:
        return None

    modifiers = set()
    key = None
    for part in parts:
        if part in MODIFIER_NAMES or part == 'control':
            modifiers.add('ctrl' if part == 'control' else part)
        elif part in ('windows',):
            modifiers.add('win')
        else:
            if key is not None:
                print(f"Invalid hotkey '{hotkey_string}': more than one non-modifier key")
                return None
            key = NAMED_KEY_ALIASES.get(part, part)

    if key is None:
        print(f"Invalid hotkey '{hotkey_string}': missing a key after modifiers")
        return None

    return modifiers, key


class HotkeyBinding:
    """One parsed shortcut. numpadN never matches dedicated arrow keys and vice versa."""

    def __init__(self, modifiers, key):
        self.modifiers = modifiers
        self.key = key
        self.numpad_digit = NUMPAD_KEY_ALIASES.get(key)
        self.display = '+'.join(sorted(modifiers) + [key]) if modifiers else key

    def modifiers_pressed(self):
        return all(
            _modifier_is_pressed(name) == (name in self.modifiers)
            for name in MODIFIER_NAMES
        )

    def matches(self, event):
        if not self.modifiers_pressed():
            return False

        if self.numpad_digit is not None:
            # Numpad 6 and Right Arrow share scan code 77; is_keypad tells them apart.
            if event.scan_code not in NUMPAD_SCAN_CODES:
                return False
            if NUMPAD_SCAN_CODES[event.scan_code] != self.numpad_digit:
                return False
            return event.is_keypad is not False

        name = normalize_key_token(event.name or '')
        name = NAMED_KEY_ALIASES.get(name, name)
        if name != self.key:
            return False
        # Dedicated arrows / nav keys must not fire for the matching numpad key
        if self.key in ('right', 'left', 'up', 'down', 'home', 'end', 'pageup', 'pagedown', 'insert', 'delete'):
            return event.is_keypad is not True
        return event.is_keypad is not True


def load_hotkey_bindings(config_path):
    """Read hotkeys.ini, creating a commented default file if it does not exist."""
    if not os.path.exists(config_path):
        try:
            with open(config_path, 'w', encoding='utf-8') as f:
                f.write(HOTKEYS_INI_TEMPLATE)
            print(f"Created default hotkeys config: {config_path}")
        except Exception as e:
            print(f"Could not create hotkeys config ({e}), using defaults")
            config_path = None

    raw = dict(DEFAULT_HOTKEYS)
    if config_path and os.path.exists(config_path):
        parser = configparser.ConfigParser()
        try:
            parser.read(config_path, encoding='utf-8')
            if parser.has_section('hotkeys'):
                for action in DEFAULT_HOTKEYS:
                    if parser.has_option('hotkeys', action):
                        raw[action] = parser.get('hotkeys', action)
        except Exception as e:
            print(f"Error reading hotkeys config: {e}")
            raw = dict(DEFAULT_HOTKEYS)

    bindings = []
    for action, hotkey_string in raw.items():
        parsed = parse_hotkey_string(hotkey_string)
        if parsed is None:
            print(f"Hotkey {action}: disabled")
            continue
        modifiers, key = parsed
        binding = HotkeyBinding(modifiers, key)
        bindings.append((action, binding))
        print(f"Hotkey {action}: {binding.display}")
    return bindings


class VoiceMeeterTray:
    def __init__(self):
        self.vm = None
        self.icon = None
        self.running = True
        self.icon_theme = ""  # "" for regular icons, "1" for white icons
        self.settings_file = get_settings_path()
        self.hotkeys_file = get_hotkeys_path()
        self.hotkeys = []
        self.load_settings()
        self.load_hotkeys()
        
    def load_settings(self):
        """Load settings from JSON file"""
        try:
            if os.path.exists(self.settings_file):
                with open(self.settings_file, 'r') as f:
                    settings = json.load(f)
                    self.icon_theme = settings.get('icon_theme', '')
                    print(f"Loaded settings: icon_theme = {'white' if self.icon_theme == '1' else 'regular'}")
            else:
                print("No settings file found, using default settings")
        except Exception as e:
            print(f"Error loading settings: {e}")
            self.icon_theme = ""  # Default to regular icons
    
    def save_settings(self):
        """Save settings to JSON file"""
        try:
            settings = {
                'icon_theme': self.icon_theme
            }
            with open(self.settings_file, 'w') as f:
                json.dump(settings, f, indent=2)
            print(f"Settings saved to: {self.settings_file}")
        except Exception as e:
            print(f"Error saving settings: {e}")

    def load_hotkeys(self):
        """Load keyboard shortcuts from hotkeys.ini"""
        print(f"Loading hotkeys from: {self.hotkeys_file}")
        self.hotkeys = load_hotkey_bindings(self.hotkeys_file)

    def open_hotkeys_config(self, item=None):
        """Open the hotkeys.ini file in the default editor"""
        if not os.path.exists(self.hotkeys_file):
            load_hotkey_bindings(self.hotkeys_file)
        try:
            os.startfile(self.hotkeys_file)
        except Exception as e:
            print(f"Could not open hotkeys config: {e}")

    def create_icon_image(self, muted=False):
        """Create a context-aware icon using custom PNG files"""
        try:
            # Get current bus states
            a1_active = self.is_bus_active('A1')  # Headset
            a2_active = self.is_bus_active('A2')  # Speakers
            
            if muted:
                # When muted, show muted.png
                icon_name = f"muted{self.icon_theme}.png"
            elif a1_active and a2_active:
                # Both active - show unmute.png
                icon_name = f"unmute{self.icon_theme}.png"
            elif a1_active and not a2_active:
                # Only headset (A2 toggled off) - show headset.png
                icon_name = f"headset{self.icon_theme}.png"
            elif a2_active and not a1_active:
                # Only speakers (A1 toggled off) - show speakers.png
                icon_name = f"speakers{self.icon_theme}.png"
            else:
                # Neither active - fallback to muted.png
                icon_name = f"muted{self.icon_theme}.png"
            
            # Load the appropriate icon from icons folder
            icon_path = resource_path(os.path.join("icons", icon_name))
            image = Image.open(icon_path)
            
            # Ensure it's the right size
            if image.size != (64, 64):
                image = image.resize((64, 64), Image.Resampling.LANCZOS)
            
            # Keep transparency - don't convert to RGB
            return image
            
        except Exception as e:
            print(f"Error loading icon {icon_path}: {e}")
            # Fallback to simple programmatic icon
            return self.create_fallback_icon(muted)

    def create_fallback_icon(self, muted=False):
        """Fallback icon if PNG files are not found"""
        image = Image.new('RGB', (64, 64), color='white')
        draw = ImageDraw.Draw(image)
        
        bg_color = 'red' if muted else 'green'
        draw.ellipse([4, 4, 60, 60], fill=bg_color, outline='black', width=2)
        
        if muted:
            draw.text((32, 32), "M", fill='white', anchor="mm")
        else:
            draw.text((32, 32), "♪", fill='white', anchor="mm")
        
        return image

    def get_tooltip(self):
        """Generate tooltip with current status"""
        if not self.vm:
            return "VoiceMeeter Controller"
        
        try:
            strip = self.vm.strip[STRIP_INDEX]
            mute_status = "MUTED" if strip.mute else "UNMUTED"
            gain = strip.gain
            a1_status = "ON" if strip.A1 else "OFF"
            a2_status = "ON" if strip.A2 else "OFF"
            
            return f"Strip {STRIP_INDEX}: {mute_status}\nGain: {gain:.1f}dB\nA1: {a1_status}, A2: {a2_status}"
        except:
            return "VoiceMeeter Controller"

    def toggle_mute(self, item=None):
        """Toggle mute and update icon"""
        if self.vm:
            current = self.vm.strip[STRIP_INDEX].mute
            new_state = not current
            self.vm.strip[STRIP_INDEX].mute = new_state
            print(f"Toggled Strip[{STRIP_INDEX}].mute from {current} to {new_state}")
            self.update_icon()

    def toggle_bus(self, bus: str):
        """Toggle bus routing"""
        if self.vm:
            current = getattr(self.vm.strip[STRIP_INDEX], bus)
            new_state = not current
            setattr(self.vm.strip[STRIP_INDEX], bus, new_state)
            print(f"Toggled Strip[{STRIP_INDEX}].{bus} from {current} to {new_state}")

    def change_gain(self, delta: float):
        """Change gain by delta amount"""
        if self.vm:
            current = self.vm.strip[STRIP_INDEX].gain
            new_gain = max(min(current + delta, 0.0), -60.0)
            self.vm.strip[STRIP_INDEX].gain = new_gain
            print(f"Changed gain Strip[{STRIP_INDEX}] from {current:.2f} to {new_gain:.2f} dB")

    def set_gain(self, value: float):
        """Set gain to specific value"""
        if self.vm:
            current = self.vm.strip[STRIP_INDEX].gain
            clamped_value = max(min(value, 0.0), -60.0)
            self.vm.strip[STRIP_INDEX].gain = clamped_value
            print(f"Set gain Strip[{STRIP_INDEX}] from {current:.1f} to {clamped_value:.1f} dB")

    def get_current_gain(self):
        """Get current gain value"""
        if self.vm:
            return self.vm.strip[STRIP_INDEX].gain
        return 0.0

    def is_muted(self):
        """Check if currently muted"""
        if self.vm:
            return self.vm.strip[STRIP_INDEX].mute
        return False

    def is_bus_active(self, bus: str):
        """Check if bus is active"""
        if self.vm:
            return getattr(self.vm.strip[STRIP_INDEX], bus)
        return False

    def update_icon(self):
        """Update the tray icon and tooltip"""
        if self.icon:
            muted = self.is_muted()
            self.icon.icon = self.create_icon_image(muted)
            self.icon.title = self.get_tooltip()

    def set_icon_theme(self, theme_suffix):
        """Set the icon theme ('' for regular, '1' for white)"""
        self.icon_theme = theme_suffix
        self.save_settings()  # Save immediately when changed
        print(f"Switched to {'white' if theme_suffix == '1' else 'regular'} icons")
        self.update_icon()

    def create_menu(self):
        """Create the context menu"""
        current_gain = self.get_current_gain()
        
        return pystray.Menu(
            pystray.MenuItem("Mute", self.toggle_mute, checked=lambda item: self.is_muted()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Bus A1 - Headset", lambda item: self.toggle_bus('A1'), checked=lambda item: self.is_bus_active('A1')),
            pystray.MenuItem("Bus A2 - Speakers", lambda item: self.toggle_bus('A2'), checked=lambda item: self.is_bus_active('A2'), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f"Gain Control (Current: {current_gain:.1f}dB)", pystray.Menu(
                pystray.MenuItem("Set to 0dB", lambda item: self.set_gain(0.0)),
                pystray.MenuItem("Set to -6dB", lambda item: self.set_gain(-6.0)),
                pystray.MenuItem("Set to -12dB", lambda item: self.set_gain(-12.0)),
                pystray.MenuItem("Set to -20dB", lambda item: self.set_gain(-20.0)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Increase (+2dB)", lambda item: self.change_gain(2.0)),
                pystray.MenuItem("Increase (+4dB)", lambda item: self.change_gain(4.0)),
                pystray.MenuItem("Decrease (-4dB)", lambda item: self.change_gain(-4.0)),
                pystray.MenuItem("Decrease (-2dB)", lambda item: self.change_gain(-2.0)),
            )),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Icon Theme", pystray.Menu(
                pystray.MenuItem("Regular Icons", lambda item: self.set_icon_theme(""), checked=lambda item: self.icon_theme == ""),
                pystray.MenuItem("White Icons", lambda item: self.set_icon_theme("1"), checked=lambda item: self.icon_theme == "1"),
            )),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Edit hotkeys...", self.open_hotkeys_config),
            pystray.MenuItem("Exit", self.quit_application)
        )

    def quit_application(self):
        """Properly quit the application"""
        self.running = False
        if self.icon:
            self.icon.stop()

    def menu_update_loop(self):
        """Background thread to periodically update the menu and icon"""
        while self.running:
            if self.icon and self.vm:
                try:
                    # Update the menu
                    self.icon.menu = self.create_menu()
                    # Update icon and tooltip
                    self.update_icon()
                except:
                    pass
            time.sleep(0.5)  # Update every 500ms

    def run_hotkey_action(self, action):
        """Dispatch a named action from the hotkeys config"""
        if action == 'toggle_mute':
            self.toggle_mute()
        elif action == 'toggle_a1':
            self.toggle_bus('A1')
        elif action == 'toggle_a2':
            self.toggle_bus('A2')
        elif action == 'gain_down':
            self.change_gain(-2.0)
        elif action == 'gain_up':
            self.change_gain(2.0)
        else:
            print(f"Unknown hotkey action: {action}")
            return
        print(f"Hotkey: {action}")

    def setup_hotkeys(self):
        """Listen for configured shortcuts. Numpad bindings ignore arrow keys."""
        def on_key_event(event):
            if event.event_type != keyboard.KEY_DOWN:
                return
            for action, binding in self.hotkeys:
                if binding.matches(event):
                    self.run_hotkey_action(action)
                    return

        keyboard.hook(on_key_event, suppress=False)

    def run(self):
        """Main run method"""
        # Enable parameter dirty tracking for real-time updates
        with voicemeeterlib.api(KIND_ID, pdirty=True) as vm:
            self.vm = vm
            
            print(f"VoiceMeeter connected! Version: {KIND_ID}")
            print(f"Initial Strip[{STRIP_INDEX}] state:")
            print(f"  Mute: {vm.strip[STRIP_INDEX].mute}")
            print(f"  A1: {vm.strip[STRIP_INDEX].A1}")
            print(f"  A2: {vm.strip[STRIP_INDEX].A2}")
            print(f"  Gain: {vm.strip[STRIP_INDEX].gain:.1f}dB")
            
            self.setup_hotkeys()

            # Create tray icon using MenuItem with default=True for left-click
            initial_icon = self.create_icon_image(self.is_muted())
            self.icon = pystray.Icon(
                "VoiceMeeter Controller",
                initial_icon,
                title=self.get_tooltip(),
                menu=self.create_menu()
            )
            
            # Start the menu update thread
            update_thread = threading.Thread(target=self.menu_update_loop, daemon=True)
            update_thread.start()
            
            print("VoiceMeeter Tray Controller started!")
            print(f"Hotkeys file: {self.hotkeys_file}")
            print("Left-click tray icon to toggle Bus A2")
            print("Right-click for menu (Edit hotkeys...)")
            
            # Run the tray icon (this blocks)
            self.icon.run()


def main():
    controller = VoiceMeeterTray()
    controller.run()


if __name__ == '__main__':
    main()
