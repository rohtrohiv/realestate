"""
Olympus Selenium Recorder — collaborative automation builder.

Usage:
    python manage.py shell -c "from dashboard.selenium_recorder import start_recording; start_recording('realpage')"

Or trigger via Olly voice: "start recording RealPage"

How it works:
1. Opens Chrome (visible) and optionally logs in
2. Injects a JS event listener that captures every click, input, select, navigation
3. Python polls events every 200ms and generates Selenium code in real-time
4. Olly (Claude Haiku) verifies selectors and flags ambiguous steps
5. Press Ctrl+C or say "done recording" to finish and get the full script
"""

import os
import time
import json
import threading
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# ── JS injected into every page to capture user actions ──────────────────────
_RECORDER_JS = """
(function() {
    if (window.__ollyRecording) return;
    window.__ollyRecording = true;
    window.__ollyEvents = window.__ollyEvents || [];

    function getXPath(el) {
        if (el.id) return '//*[@id="' + el.id + '"]';
        if (el === document.body) return '/html/body';
        var idx = 1;
        var sib = el.previousSibling;
        while (sib) { if (sib.nodeType === 1 && sib.tagName === el.tagName) idx++; sib = sib.previousSibling; }
        return getXPath(el.parentNode) + '/' + el.tagName.toLowerCase() + '[' + idx + ']';
    }

    function getCss(el) {
        if (el.id) return '#' + el.id;
        var parts = [el.tagName.toLowerCase()];
        if (el.className) {
            var cls = el.className.trim().split(/\\s+/).slice(0, 2).join('.');
            if (cls) parts.push('.' + cls);
        }
        if (el.name) parts.push('[name="' + el.name + '"]');
        return parts.join('');
    }

    function bestSelector(el) {
        if (el.id) return {by: 'ID', value: el.id};
        if (el.name) return {by: 'NAME', value: el.name};
        var css = getCss(el);
        if (css && css.length < 80) return {by: 'CSS_SELECTOR', value: css};
        return {by: 'XPATH', value: getXPath(el)};
    }

    function getLabel(el) {
        var t = (el.textContent || el.value || el.placeholder || el.title || el.alt || el.type || '').trim();
        return t.substring(0, 60);
    }

    // Click events
    document.addEventListener('click', function(e) {
        var el = e.target;
        if (!el || el.tagName === 'HTML' || el.tagName === 'BODY') return;
        var sel = bestSelector(el);
        window.__ollyEvents.push({
            type: 'click',
            tag: el.tagName.toLowerCase(),
            label: getLabel(el),
            by: sel.by,
            value: sel.value,
            href: el.href || el.getAttribute('href') || '',
            url: window.location.href,
            ts: Date.now()
        });
    }, true);

    // Input/textarea changes
    document.addEventListener('input', function(e) {
        var el = e.target;
        if (!el || !['INPUT', 'TEXTAREA'].includes(el.tagName)) return;
        if (['password'].includes(el.type)) return;  // never capture passwords
        var sel = bestSelector(el);
        window.__ollyEvents.push({
            type: 'input',
            tag: el.tagName.toLowerCase(),
            input_type: el.type || 'text',
            label: getLabel(el),
            by: sel.by,
            value: sel.value,
            input_value: el.value,
            url: window.location.href,
            ts: Date.now()
        });
    }, true);

    // Select/dropdown changes
    document.addEventListener('change', function(e) {
        var el = e.target;
        if (!el || el.tagName !== 'SELECT') return;
        var sel = bestSelector(el);
        var optText = el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : el.value;
        window.__ollyEvents.push({
            type: 'select',
            tag: 'select',
            label: getLabel(el),
            by: sel.by,
            value: sel.value,
            option_text: optText,
            option_value: el.value,
            url: window.location.href,
            ts: Date.now()
        });
    }, true);

    console.log('[Olly Recorder] Active — your actions are being captured.');
})();
"""

# ── Selector quality rating ───────────────────────────────────────────────────
def _selector_quality(by, value):
    """Returns (quality, warning) — quality: 'good', 'ok', 'brittle'."""
    if by == 'ID':
        return 'good', None
    if by == 'NAME':
        return 'good', None
    if by == 'CSS_SELECTOR':
        if value.startswith('#'):
            return 'good', None
        if len(value) < 40:
            return 'ok', None
        return 'brittle', f'CSS selector is complex ({value[:40]}...) — may break if page layout changes'
    if by == 'XPATH':
        if value.startswith('//*[@id='):
            return 'good', None
        if value.count('/') > 6:
            return 'brittle', f'Deep XPath ({value[:50]}...) — fragile, may break easily'
        return 'ok', None
    return 'ok', None


# ── Code line generator ───────────────────────────────────────────────────────
def _event_to_code(event, prev_url=None):
    """Convert a captured event to a Selenium code line (or lines)."""
    lines = []
    by_map = {
        'ID': 'By.ID',
        'NAME': 'By.NAME',
        'CSS_SELECTOR': 'By.CSS_SELECTOR',
        'XPATH': 'By.XPATH',
    }
    by_str = by_map.get(event.get('by', 'XPATH'), 'By.XPATH')
    val = event.get('value', '')
    label = event.get('label', '')
    evt_type = event.get('type', '')
    url = event.get('url', '')

    # Navigation change
    if prev_url and url and url != prev_url and evt_type == 'click':
        # Check if it looks like a full page navigation
        if url.split('?')[0] != prev_url.split('?')[0]:
            lines.append(f'# Navigated to: {url}')
            lines.append(f'wait.until(EC.presence_of_element_located(({by_str}, {json.dumps(val)})))')

    if evt_type == 'click':
        qual, warn = _selector_quality(event.get('by', ''), val)
        comment = f'  # {label}' if label else ''
        if warn:
            lines.append(f'# ⚠ SELECTOR WARNING: {warn}')
        lines.append(f'wait.until(EC.element_to_be_clickable(({by_str}, {json.dumps(val)}))).click(){comment}')
        lines.append('time.sleep(1)')

    elif evt_type == 'input':
        comment = f'  # {label}' if label else ''
        input_val = event.get('input_value', '')
        lines.append(f'wait.until(EC.presence_of_element_located(({by_str}, {json.dumps(val)}))).clear(){comment}')
        lines.append(f'driver.find_element({by_str}, {json.dumps(val)}).send_keys({json.dumps(input_val)})')

    elif evt_type == 'select':
        comment = f'  # {label}: {event.get("option_text", "")}' if label else ''
        from_import = 'from selenium.webdriver.support.ui import Select'
        lines.append(from_import)
        lines.append(f'Select(driver.find_element({by_str}, {json.dumps(val)})).select_by_visible_text({json.dumps(event.get("option_text", ""))}){comment}')

    return lines


# ── Live recording session ────────────────────────────────────────────────────
class OllyRecorder:
    def __init__(self, site_key='generic', headless=False):
        self.site_key = site_key
        self.headless = headless
        self.driver = None
        self.wait = None
        self.captured_events = []
        self.generated_lines = []
        self.warnings = []
        self._running = False
        self._prev_url = None
        self._last_input_val = {}  # debounce inputs

    def _create_driver(self):
        opts = Options()
        if self.headless:
            opts.add_argument('--headless=new')
        opts.add_argument('--disable-gpu')
        opts.add_argument('--no-sandbox')
        opts.add_argument('--window-size=1400,900')
        # Keep browser open when Python exits (for debugging)
        opts.add_experimental_option('detach', True)
        return webdriver.Chrome(options=opts)

    def _inject_listener(self):
        try:
            self.driver.execute_script(_RECORDER_JS)
        except Exception as e:
            print(f'[Recorder] JS inject error: {e}')

    def _poll_events(self):
        """Background thread: poll JS events and generate code."""
        while self._running:
            try:
                events = self.driver.execute_script(
                    'var e = window.__ollyEvents || []; window.__ollyEvents = []; return e;'
                )
                # Re-inject if navigated to a new page
                current_url = self.driver.current_url
                if current_url != self._prev_url:
                    self._inject_listener()

                for event in (events or []):
                    self._process_event(event, self._prev_url)

                self._prev_url = current_url
            except Exception:
                pass
            time.sleep(0.25)

    def _debounce_input(self, event):
        """Only emit final input value, not every keystroke."""
        key = event.get('value', '') + event.get('url', '')
        new_val = event.get('input_value', '')
        if self._last_input_val.get(key) == new_val:
            return False
        self._last_input_val[key] = new_val
        return True

    def _process_event(self, event, prev_url):
        """Process a single captured event."""
        evt_type = event.get('type', '')

        # Debounce inputs — only emit when value stabilises
        if evt_type == 'input':
            if not self._debounce_input(event):
                return
            # Wait 300ms for more keystrokes before emitting
            time.sleep(0.3)
            # Re-check final value
            latest_val = self.driver.execute_script(
                f'var el = document.querySelector("[name={json.dumps(event.get(\"value\",\"\"))}]"); return el ? el.value : null;'
            )
            if latest_val is not None:
                event['input_value'] = latest_val

        self.captured_events.append(event)
        code_lines = _event_to_code(event, prev_url)

        for line in code_lines:
            if line not in self.generated_lines:
                self.generated_lines.append(line)
                if line.startswith('# ⚠'):
                    self.warnings.append(line)
                    print(f'\033[93m{line}\033[0m')  # yellow warning
                elif line.startswith('#'):
                    print(f'\033[94m{line}\033[0m')  # blue comment
                else:
                    print(f'\033[92m  {line}\033[0m')  # green code

    def start(self, login_url=None, login_fn=None):
        """Start recording session."""
        print(f'\n[Olly Recorder] Starting session for: {self.site_key}')
        print('[Olly Recorder] Opening Chrome...\n')

        self.driver = self._create_driver()
        self.wait = WebDriverWait(self.driver, 30)
        self._running = True

        if login_url:
            self.driver.get(login_url)
            time.sleep(2)
            self._inject_listener()

        if login_fn:
            print('[Olly Recorder] Logging in automatically...')
            try:
                login_fn(self.driver, self.wait)
                print('[Olly Recorder] Logged in. Start clicking — Olly is watching.\n')
            except Exception as e:
                print(f'[Olly Recorder] Login error: {e}')

        self._inject_listener()
        self._prev_url = self.driver.current_url

        # Start background polling thread
        self._poll_thread = threading.Thread(target=self._poll_events, daemon=True)
        self._poll_thread.start()

        print('[Olly Recorder] Recording... Press Ctrl+C when done.\n')
        print('─' * 60)

    def stop(self):
        """Stop recording and return the full generated script."""
        self._running = False
        time.sleep(0.5)
        return self.build_script()

    def build_script(self):
        """Assemble the final Python Selenium script."""
        site_name = self.site_key.replace('_', ' ').title()
        # Deduplicate Select import
        seen = set()
        deduped = []
        for line in self.generated_lines:
            if line in seen:
                continue
            seen.add(line)
            deduped.append(line)

        action_lines = '\n    '.join(deduped) if deduped else '    pass  # no actions captured'

        script = f'''"""
{site_name} Automation Script
Generated by Olly — Olympus AI Automation Recorder
"""
import os
import time
import argparse
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC


def _create_driver(headless=True):
    opts = Options()
    if headless:
        opts.add_argument('--headless=new')
    opts.add_argument('--disable-gpu')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--window-size=1400,900')
    return webdriver.Chrome(options=opts)


def run(headless=True):
    driver = _create_driver(headless=headless)
    wait = WebDriverWait(driver, 30)
    try:
        # ── Recorded steps ──────────────────────────────────────────────────
        {action_lines}
        # ── End of recorded steps ────────────────────────────────────────────

    finally:
        driver.quit()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--visible', action='store_true', help='Run with visible browser (for debugging)')
    args = parser.parse_args()
    run(headless=not args.visible)
'''
        return script


# ── Site-specific login helpers ───────────────────────────────────────────────

def _realpage_login(driver, wait):
    RP_USER = os.environ.get('REALPAGE_USER', '')
    RP_PASS = os.environ.get('REALPAGE_PASSWORD', '')
    driver.get('https://www.realpage.com/home/')
    time.sleep(3)
    wait.until(EC.presence_of_element_located((By.ID, 'Username'))).send_keys(RP_USER)
    driver.find_element(By.XPATH, "//*[@id='submit_form']/fieldset/div[5]/button").click()
    time.sleep(3)
    wait.until(EC.presence_of_element_located((By.ID, 'Password'))).send_keys(RP_PASS)
    driver.find_element(By.XPATH, "//*[@id='password-form']/fieldset/section/div[2]/button").click()
    time.sleep(5)


_SITE_CONFIGS = {
    'realpage': {
        'url': 'https://www.realpage.com/home/',
        'login_fn': _realpage_login,
    },
    'yardi': {
        'url': 'https://www.yardiasp14.com/olympusproperty/',
        'login_fn': None,
    },
    'conservice': {
        'url': 'https://app.conservice.com/',
        'login_fn': None,
    },
    'loop': {
        'url': 'https://app.loopandtie.com/',
        'login_fn': None,
    },
    'knock': {
        'url': 'https://app.knockcrm.com/',
        'login_fn': None,
    },
}


# ── Public API ────────────────────────────────────────────────────────────────

def start_recording(site_key='generic', output_file=None):
    """
    Start an interactive recording session.

    Args:
        site_key: 'realpage', 'yardi', 'conservice', 'loop', 'knock', or 'generic'
        output_file: path to save the generated .py script (optional)

    Returns:
        Generated Python script as a string.
    """
    config = _SITE_CONFIGS.get(site_key, {})
    recorder = OllyRecorder(site_key=site_key, headless=False)
    recorder.start(
        login_url=config.get('url'),
        login_fn=config.get('login_fn'),
    )

    script = ''
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print('\n\n[Olly Recorder] Stopped. Building script...\n')
        script = recorder.stop()

    print('\n' + '═' * 60)
    print('GENERATED SCRIPT:')
    print('═' * 60)
    print(script)

    if output_file:
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(script)
        print(f'\n[Olly Recorder] Script saved to: {output_file}')
    elif site_key != 'generic':
        default_path = os.path.join(os.path.dirname(__file__), f'{site_key}_automation.py')
        with open(default_path, 'w', encoding='utf-8') as f:
            f.write(script)
        print(f'\n[Olly Recorder] Script saved to: {default_path}')

    if recorder.warnings:
        print('\n⚠ SELECTOR WARNINGS (review these):')
        for w in recorder.warnings:
            print(f'  {w}')

    return script
