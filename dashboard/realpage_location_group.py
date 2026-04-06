"""Reusable Selenium script to create a RealPage Location Group.

Pops up dialogs to ask for:
1. Location Group ID and Name
2. Excel file with property numbers (file picker)
3. Which column has the property numbers

Then logs in, navigates to Financial Suite > Location Groups,
creates a new group, and adds all properties.

Usage: python dashboard/realpage_location_group.py
"""
import os
import time
import tkinter as tk
from tkinter import filedialog, simpledialog, messagebox
import openpyxl
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import (
    TimeoutException, NoSuchElementException, UnexpectedAlertPresentException
)

# -- RealPage credentials (set REALPAGE_USER and REALPAGE_PASSWORD in .env) --
RP_USER = os.environ.get('REALPAGE_USER', 'revenuemanagement@olympusproperty.com')
RP_PASS = os.environ.get('REALPAGE_PASSWORD', '')
RP_LOGIN_URL = 'https://www.realpage.com/home/'
RP_FINANCIAL_SUITE = (
    'https://www.realpage.com/home/product-redirect.html?prod=8&persona=362742'
)


def get_user_inputs():
    """Show tkinter dialogs for Group ID, Name, file, and column."""
    root = tk.Tk()
    root.withdraw()

    # 1. Group ID
    group_id = simpledialog.askstring(
        'Location Group ID',
        'Enter the Location Group ID (no spaces):',
        parent=root
    )
    if not group_id:
        messagebox.showerror('Cancelled', 'No Group ID provided.')
        return None

    # 2. Group Name
    group_name = simpledialog.askstring(
        'Location Group Name',
        'Enter the Location Group Name:',
        parent=root
    )
    if not group_name:
        messagebox.showerror('Cancelled', 'No Group Name provided.')
        return None

    # 3. File picker
    file_path = filedialog.askopenfilename(
        title='Select Excel file with property numbers',
        filetypes=[('Excel files', '*.xlsx *.xls'), ('All files', '*.*')],
        parent=root
    )
    if not file_path:
        messagebox.showerror('Cancelled', 'No file selected.')
        return None

    # 4. Read column headers and ask which one
    try:
        wb = openpyxl.load_workbook(file_path, read_only=True)
        ws = wb.active
        headers = []
        for col_idx, cell in enumerate(next(ws.iter_rows(min_row=1, max_row=1, values_only=False)), 1):
            header = cell.value
            col_letter = openpyxl.utils.get_column_letter(col_idx)
            label = f'{col_letter}: {header}' if header else f'{col_letter}: (empty)'
            headers.append((col_idx, label))
        wb.close()
    except Exception as e:
        messagebox.showerror('Error', f'Could not read file:\n{e}')
        return None

    # Column picker dialog
    col_win = tk.Toplevel(root)
    col_win.title('Select Column')
    col_win.geometry('400x350')
    col_win.resizable(False, False)

    tk.Label(col_win, text='Which column has the property numbers?',
             font=('Arial', 11, 'bold'), pady=10).pack()

    listbox = tk.Listbox(col_win, font=('Arial', 10), height=12)
    for _, label in headers:
        listbox.insert(tk.END, label)
    if headers:
        listbox.selection_set(0)
    listbox.pack(fill=tk.BOTH, expand=True, padx=20, pady=5)

    selected_col = [None]

    def on_ok():
        sel = listbox.curselection()
        if sel:
            selected_col[0] = headers[sel[0]][0]
        col_win.destroy()

    def on_cancel():
        col_win.destroy()

    btn_frame = tk.Frame(col_win)
    btn_frame.pack(pady=10)
    tk.Button(btn_frame, text='OK', command=on_ok, width=10).pack(side=tk.LEFT, padx=5)
    tk.Button(btn_frame, text='Cancel', command=on_cancel, width=10).pack(side=tk.LEFT, padx=5)

    col_win.grab_set()
    root.wait_window(col_win)

    if selected_col[0] is None:
        messagebox.showerror('Cancelled', 'No column selected.')
        return None

    root.destroy()

    return {
        'group_id': group_id,
        'group_name': group_name,
        'file_path': file_path,
        'column': selected_col[0],
    }


def get_property_numbers(file_path, column):
    """Read unique property numbers from the specified column of the Excel."""
    wb = openpyxl.load_workbook(file_path, read_only=True)
    ws = wb.active
    seen = set()
    props = []
    for row in ws.iter_rows(min_row=2, min_col=column, max_col=column, values_only=True):
        val = row[0]
        if val is not None:
            # Handle numeric or string values
            try:
                num = str(int(float(val)))
            except (ValueError, TypeError):
                num = str(val).strip()
            if num and num not in seen:
                seen.add(num)
                props.append(num)
    wb.close()
    return props


def create_driver():
    """Create a visible Chrome WebDriver."""
    opts = Options()
    opts.add_argument('--disable-gpu')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--window-size=1920,1080')
    return webdriver.Chrome(options=opts)


def dismiss_alert(driver):
    """Dismiss any open alert dialog (click Cancel/No)."""
    try:
        alert = driver.switch_to.alert
        print(f'  Dismissing alert: {alert.text}')
        alert.dismiss()
        time.sleep(0.5)
        return True
    except Exception:
        return False


def login(driver, wait):
    """Login to RealPage Unified Platform."""
    print('Logging in to RealPage...')
    driver.get(RP_LOGIN_URL)
    time.sleep(3)

    wait.until(EC.presence_of_element_located((By.ID, 'Username'))).send_keys(RP_USER)
    driver.find_element(
        By.XPATH, "//*[@id='submit_form']/fieldset/div[5]/button"
    ).click()
    time.sleep(3)

    wait.until(EC.presence_of_element_located((By.ID, 'Password'))).send_keys(RP_PASS)
    driver.find_element(
        By.XPATH, "//*[@id='password-form']/fieldset/section/div[2]/button"
    ).click()
    time.sleep(5)
    print('Login complete.')


def navigate_to_financial_suite(driver, wait):
    """Navigate to Financial Suite via redirect URL."""
    print('Navigating to Financial Suite...')
    original_window = driver.current_window_handle

    driver.get(RP_FINANCIAL_SUITE)
    time.sleep(10)

    if len(driver.window_handles) > 1:
        for handle in driver.window_handles:
            if handle != original_window:
                driver.switch_to.window(handle)
                break
        time.sleep(5)
        print('Switched to new tab.')

    print(f'URL: {driver.current_url}')
    print('On Financial Suite home page.')


def navigate_to_location_groups(driver, wait):
    """Navigate: Applications (hover) > Reports > Company > Location."""
    actions = ActionChains(driver)

    print('Hovering over Applications...')
    try:
        apps_link = wait.until(EC.presence_of_element_located(
            (By.XPATH, "//a[contains(text(), 'Applications')]"
                        " | //span[contains(text(), 'Applications')]/..")
        ))
        actions.move_to_element(apps_link).perform()
        time.sleep(2)

        print('Clicking Reports...')
        reports_link = wait.until(EC.element_to_be_clickable(
            (By.ID, 'reportcenter')
        ))
        actions = ActionChains(driver)
        actions.move_to_element(reports_link).click().perform()
        time.sleep(5)

        if len(driver.window_handles) > 1:
            driver.switch_to.window(driver.window_handles[-1])
            time.sleep(3)

    except TimeoutException:
        print('Could not find Applications menu.')
        driver.save_screenshot('C:/Users/Administrator/AppData/Local/Temp/rp_debug.png')
        return False

    # Company > Location
    time.sleep(3)
    try:
        company = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//a[contains(text(), 'Company')]")
        ))
        ActionChains(driver).move_to_element(company).click().perform()
        time.sleep(3)
        print('Clicked Company.')
    except TimeoutException:
        print('Company not found - trying Location directly...')

    try:
        location = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//a[@data-favname='Location groups']")
        ))
        ActionChains(driver).move_to_element(location).click().perform()
        time.sleep(5)
        print('Clicked Location.')
    except TimeoutException:
        print('Location link not found.')
        return False

    # Switch to iamain iframe
    time.sleep(2)
    try:
        iframe = driver.find_element(By.NAME, 'iamain')
        driver.switch_to.frame(iframe)
        print('Switched to iamain iframe.')
    except NoSuchElementException:
        iframes = driver.find_elements(By.TAG_NAME, 'iframe')
        if iframes:
            driver.switch_to.frame(iframes[0])
            print('Switched to first iframe.')

    time.sleep(2)
    print('On Location groups page.')
    return True


def create_new_group(driver, wait, group_id, group_name):
    """Click Add, fill in Group ID, Name, and select Specific members."""
    print('Looking for Add button...')
    try:
        add_btn = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//a[text()='Add'] | //a[contains(text(), 'Add')]"
                        " | //button[contains(text(), 'Add')]")
        ))
        add_btn.click()
        time.sleep(5)
        print('Clicked Add.')
    except TimeoutException:
        print('Add button not found.')
        return False

    # Group ID
    try:
        id_input = wait.until(EC.presence_of_element_located(
            (By.ID, '_obj__ID')
        ))
        id_input.clear()
        id_input.send_keys(group_id)
        print(f'Set ID: {group_id}')
    except Exception as e:
        print(f'Could not set ID: {e}')

    # Name
    try:
        name_input = wait.until(EC.presence_of_element_located(
            (By.ID, '_obj__NAME')
        ))
        name_input.clear()
        name_input.send_keys(group_name)
        print(f'Set Name: {group_name}')
    except Exception as e:
        print(f'Could not set Name: {e}')
        return False

    # Select "Specific members" to show Members grid
    try:
        print('Setting Group Type to Specific members...')
        gt_button = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//button[@data-id='_obj__GROUPTYPE']")
        ))
        gt_button.click()
        time.sleep(1)
        specific_opt = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//span[text()='Specific members']/..")
        ))
        specific_opt.click()
        time.sleep(3)
        print('Selected Specific members.')
    except Exception:
        # JS fallback
        try:
            driver.execute_script(
                "var sel = document.getElementById('_obj__GROUPTYPE');"
                "sel.value = 'SPECIFIC';"
                "sel.dispatchEvent(new Event('change'));"
            )
            time.sleep(3)
            print('Set Specific members via JS.')
        except Exception:
            print('WARNING: Could not set Group Type.')

    time.sleep(2)
    return True


def add_all_properties(driver, wait, prop_numbers):
    """Add each property to the Members list.

    Types property number, uses arrow-down + enter for autocomplete.
    If not found, dismisses alert and clears input (no empty rows).
    Only clicks + to add new row when a property is successfully added.
    """
    total = len(prop_numbers)
    added = 0
    skipped = 0
    failed = 0

    print(f'\nAdding {total} properties...\n')

    row_idx = 0

    # Verify row 0 exists
    try:
        driver.find_element(By.ID, '_obj__MEMBERS_0_-_obj__LOCATIONID')
    except NoSuchElementException:
        print('Waiting for Members grid...')
        time.sleep(3)
        try:
            driver.find_element(By.ID, '_obj__MEMBERS_0_-_obj__LOCATIONID')
        except NoSuchElementException:
            print('ERROR: Members grid not found.')
            return 0

    for i, num in enumerate(prop_numbers):
        print(f'[{i+1}/{total}] "{num}--"', end=' ', flush=True)

        # Dismiss any lingering alert first
        dismiss_alert(driver)

        try:
            input_id = f'_obj__MEMBERS_{row_idx}_-_obj__LOCATIONID'
            try:
                member_input = driver.find_element(By.ID, input_id)
            except NoSuchElementException:
                # Click + on last row
                rows = driver.find_elements(By.XPATH,
                    "//table[@id='table__obj__MEMBERS']//tbody//tr")
                if rows:
                    plus_btns = rows[-1].find_elements(By.XPATH,
                        ".//i[contains(@class, 'fa-plus')]/..")
                    if plus_btns:
                        plus_btns[0].click()
                        time.sleep(1)
                try:
                    member_input = driver.find_element(By.ID, input_id)
                except NoSuchElementException:
                    print(f'ERROR: Cannot find input {input_id}')
                    failed += 1
                    row_idx += 1
                    continue

            # Type property number and use keyboard to select
            member_input.clear()
            member_input.send_keys(str(num))
            time.sleep(1.5)
            member_input.send_keys(Keys.ARROW_DOWN)
            time.sleep(0.3)
            member_input.send_keys(Keys.RETURN)
            time.sleep(1)

            # Check if an alert appeared (property not in list)
            alert_dismissed = dismiss_alert(driver)
            if alert_dismissed:
                # Property not found - clear and reuse this row
                try:
                    member_input = driver.find_element(By.ID, input_id)
                    member_input.clear()
                except Exception:
                    pass
                skipped += 1
                print('SKIP (not in list)')
                continue

            # Check value
            val = member_input.get_attribute('value').strip()
            if val and str(num) in val and '--' in val:
                added += 1
                print(f'-> {val} OK')
                # Click + for next row
                time.sleep(0.3)
                try:
                    current_row = driver.find_element(By.ID, f'tr__obj__MEMBERS_{row_idx}')
                    plus_btn = current_row.find_element(By.XPATH,
                        ".//i[contains(@class, 'fa-plus')]/..")
                    plus_btn.click()
                    time.sleep(0.8)
                    row_idx += 1
                except NoSuchElementException:
                    plus_buttons = driver.find_elements(By.XPATH,
                        "//table[@id='table__obj__MEMBERS']//i[contains(@class, 'fa-plus')]/..")
                    if plus_buttons:
                        plus_buttons[-1].click()
                        time.sleep(0.8)
                        row_idx += 1
            else:
                # Try with -- suffix
                member_input.clear()
                member_input.send_keys(f'{num}--')
                time.sleep(1.5)
                member_input.send_keys(Keys.ARROW_DOWN)
                time.sleep(0.3)
                member_input.send_keys(Keys.RETURN)
                time.sleep(1)

                alert_dismissed = dismiss_alert(driver)
                if alert_dismissed:
                    try:
                        member_input = driver.find_element(By.ID, input_id)
                        member_input.clear()
                    except Exception:
                        pass
                    skipped += 1
                    print('SKIP (not in list)')
                    continue

                val = member_input.get_attribute('value').strip()
                if val and str(num) in val and '--' in val:
                    added += 1
                    print(f'-> {val} OK')
                    time.sleep(0.3)
                    try:
                        current_row = driver.find_element(By.ID, f'tr__obj__MEMBERS_{row_idx}')
                        plus_btn = current_row.find_element(By.XPATH,
                            ".//i[contains(@class, 'fa-plus')]/..")
                        plus_btn.click()
                        time.sleep(0.8)
                        row_idx += 1
                    except NoSuchElementException:
                        plus_buttons = driver.find_elements(By.XPATH,
                            "//table[@id='table__obj__MEMBERS']//i[contains(@class, 'fa-plus')]/..")
                        if plus_buttons:
                            plus_buttons[-1].click()
                            time.sleep(0.8)
                            row_idx += 1
                else:
                    member_input.clear()
                    skipped += 1
                    print('SKIP (not in dropdown)')

        except UnexpectedAlertPresentException:
            dismiss_alert(driver)
            skipped += 1
            print('SKIP (alert)')
        except Exception as e:
            print(f'ERROR: {e}')
            dismiss_alert(driver)
            failed += 1
            try:
                m = driver.find_element(By.ID, f'_obj__MEMBERS_{row_idx}_-_obj__LOCATIONID')
                m.clear()
            except Exception:
                row_idx += 1

        if (i + 1) % 25 == 0:
            print(f'\n  Progress: {added} added, {skipped} skipped, {failed} failed\n')

    # Dismiss any final alert
    dismiss_alert(driver)

    print(f'\n{"="*50}')
    print(f'Done! Added: {added}, Skipped: {skipped}, Failed: {failed}')
    return added


def save_group(driver, wait):
    """Click Save button."""
    dismiss_alert(driver)
    try:
        save_btn = wait.until(EC.element_to_be_clickable(
            (By.ID, 'savebuttid')
        ))
        save_btn.click()
        time.sleep(5)
        dismiss_alert(driver)  # Handle any save confirmation
        print('Saved!')
        return True
    except TimeoutException:
        try:
            save_btn = driver.find_element(By.XPATH,
                "//button[contains(text(), 'Save')]")
            save_btn.click()
            time.sleep(5)
            print('Saved (fallback)!')
            return True
        except NoSuchElementException:
            print('Save button not found.')
            return False


def main():
    # Step 0: Get user inputs via GUI dialogs
    inputs = get_user_inputs()
    if not inputs:
        print('Cancelled by user.')
        return

    group_id = inputs['group_id']
    group_name = inputs['group_name']
    file_path = inputs['file_path']
    column = inputs['column']

    prop_numbers = get_property_numbers(file_path, column)
    print(f'Loaded {len(prop_numbers)} unique property numbers from column {column}.')

    if not prop_numbers:
        print('No property numbers found. Exiting.')
        return

    driver = create_driver()
    wait = WebDriverWait(driver, 20)

    try:
        login(driver, wait)
        navigate_to_financial_suite(driver, wait)

        if not navigate_to_location_groups(driver, wait):
            print('\nNavigation failed.')
            driver.save_screenshot('C:/Users/Administrator/AppData/Local/Temp/rp_debug_final.png')
            print('Browser staying open for debugging.')
            while True:
                time.sleep(60)

        if not create_new_group(driver, wait, group_id, group_name):
            print('\nCreate group failed. Browser staying open.')
            while True:
                time.sleep(60)

        count = add_all_properties(driver, wait, prop_numbers)

        if count > 0:
            save_group(driver, wait)

        print(f'\nAll done! {count} properties added. Browser staying open.')
        while True:
            time.sleep(60)

    except KeyboardInterrupt:
        print('\nClosing...')
    except Exception as e:
        print(f'\nError: {e}')
        import traceback
        traceback.print_exc()
        driver.save_screenshot('C:/Users/Administrator/AppData/Local/Temp/rp_debug_error.png')
        print('Browser staying open.')
        while True:
            time.sleep(60)
    finally:
        driver.quit()


if __name__ == '__main__':
    main()
