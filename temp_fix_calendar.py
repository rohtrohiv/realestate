import sys
sys.stdout.reconfigure(encoding="utf-8")

fpath = r"templates\dashboard\delinquency_drillthrough.html"
with open(fpath, "r", encoding="utf-8") as f:
    content = f.read()

count = 0

# === REPLACEMENT 1: Card HTML ===
old1 = """<article class="metric-card" style="position:relative;">
  <div class="kpi-card-top">
    <span>Delinquent As Of</span>
    <div class="kpi-icon-plain snapshot-date-trigger" id="snapshotDateTrigger" data-tip="Click to select a specific daily snapshot date." style="cursor:pointer;">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>
    </div>
  </div>
  <strong id="snapshotDateDisplay">{%% if metrics.delinquency_as_of %%}{{ metrics.delinquency_as_of }}{%% else %%}--{%% endif %%}</strong>
  <!-- Snapshot date picker dropdown -->
  <div id="snapshotDatePicker" class="snapshot-date-picker" style="display:none;">
    <div class="snapshot-date-header">Select Snapshot Date</div>
    <div class="snapshot-date-list" id="snapshotDateList"></div>
    <div class="snapshot-date-footer">
      <button type="button" class="snapshot-date-clear" id="snapshotDateClear">Show Latest</button>
    </div>
  </div>
</article>"""
print("Marker 1 found:", old1 in content)
