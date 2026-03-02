(function(){
  class DrillTableController {
    constructor(card){
      this.card = card;
      this.table = card.querySelector('table');
      this.tbody = this.table ? this.table.tBodies[0] : null;
      this.searchInput = card.querySelector('.js-drill-table-search');
      this.emptyNotice = card.querySelector('.js-drill-table-empty');
      this.currentSearch = '';
      this.currentSort = null;
      this.originalRows = [];
      this.filteredRows = [];
      this._storageKey = 'drillCols_' + location.pathname;
    }

    init(){
      // Always attach column toggle/reorder/resize/sticky (even if table is empty)
      this._attachColumnToggle();
      this._attachColumnReorder();
      this._attachColumnResize();
      this._attachStickyHeader();

      if(!this.table || !this.tbody || !this.tbody.rows.length){
        return;
      }
      this.originalRows = Array.from(this.tbody.rows);
      this.originalRows.forEach((row, idx) => {
        row.dataset.searchValue = this._normalize(row.textContent);
        row.dataset.originalIndex = idx;
      });
      this.filteredRows = this.originalRows.slice();
      this._attachSearch();
      this._attachSorting();
      this._apply();
    }

    /* ── Search ── */
    _normalize(value){
      return (value || '').toString().replace(/\s+/g, ' ').trim().toLowerCase();
    }

    _attachSearch(){
      if(!this.searchInput){
        return;
      }
      this.searchInput.disabled = false;
      this.searchInput.addEventListener('input', () => {
        this.currentSearch = this._normalize(this.searchInput.value);
        this.filteredRows = this.currentSearch
          ? this.originalRows.filter(row => row.dataset.searchValue.includes(this.currentSearch))
          : this.originalRows.slice();
        this._apply();
      });
    }

    /* ── Sorting ── */
    _attachSorting(){
      this.sortButtons = Array.from(this.card.querySelectorAll('.table-sort'));
      if(!this.sortButtons.length){
        return;
      }
      this.sortButtons.forEach(btn => {
        btn.addEventListener('click', () => {
          const index = Number(btn.dataset.sortIndex);
          if(Number.isNaN(index)){
            return;
          }
          if(this.currentSort && this.currentSort.index === index){
            if(this.currentSort.direction === 'asc'){
              this.currentSort.direction = 'desc';
            }else if(this.currentSort.direction === 'desc'){
              this.currentSort = null;
            }else{
              this.currentSort.direction = 'asc';
            }
          }else{
            this.currentSort = { index, direction: 'asc' };
          }
          this._updateSortIndicators();
          this._apply();
        });
      });
    }

    _updateSortIndicators(){
      if(!this.sortButtons){
        return;
      }
      this.sortButtons.forEach(btn => {
        const indicator = btn.querySelector('.sort-indicator');
        const isActive = this.currentSort && Number(btn.dataset.sortIndex) === this.currentSort.index;
        btn.classList.toggle('is-sorted', Boolean(isActive));
        if(!indicator){
          return;
        }
        if(!isActive){
          indicator.textContent = '↕';
          btn.setAttribute('aria-label', `Sort by ${btn.textContent.trim()}`);
        }else if(this.currentSort.direction === 'asc'){
          indicator.textContent = '↑';
          btn.setAttribute('aria-label', `Sort ${btn.textContent.trim()} ascending`);
        }else if(this.currentSort.direction === 'desc'){
          indicator.textContent = '↓';
          btn.setAttribute('aria-label', `Sort ${btn.textContent.trim()} descending`);
        }
      });
    }

    _apply(){
      const rowsToShow = this.filteredRows.slice();
      if(this.currentSort){
        rowsToShow.sort((a, b) => this._compareRows(a, b));
        if(this.currentSort.direction === 'desc'){
          rowsToShow.reverse();
        }
      }
      const visible = new Set(rowsToShow);
      rowsToShow.forEach(row => {
        row.style.display = '';
        this.tbody.appendChild(row);
      });
      this.originalRows.forEach(row => {
        if(visible.has(row)){
          return;
        }
        row.style.display = 'none';
        this.tbody.appendChild(row);
      });
      if(this.emptyNotice){
        this.emptyNotice.style.display = rowsToShow.length ? 'none' : '';
      }
    }

    _compareRows(a, b){
      const idx = this.currentSort ? this.currentSort.index : 0;
      const aCell = a.cells[idx];
      const bCell = b.cells[idx];
      const aVal = this._extractValue(aCell);
      const bVal = this._extractValue(bCell);
      if(aVal < bVal){
        return -1;
      }
      if(aVal > bVal){
        return 1;
      }
      const aIdx = Number(a.dataset.originalIndex || 0);
      const bIdx = Number(b.dataset.originalIndex || 0);
      return aIdx - bIdx;
    }

    _extractValue(cell){
      if(!cell){
        return '';
      }
      const sortValue = cell.getAttribute('data-sort-value');
      const raw = sortValue !== null ? sortValue : cell.textContent;
      const normalized = (raw || '').toString().trim();
      const numericCandidate = Number(normalized.replace(/[^0-9.-]+/g, ''));
      if(!Number.isNaN(numericCandidate) && /[0-9]/.test(normalized)){
        return numericCandidate;
      }
      return normalized.toLowerCase();
    }

    /* ── Column Visibility Toggle ── */
    _attachColumnToggle(){
      const btn = this.card.querySelector('.js-column-toggle-btn');
      const dropdown = this.card.querySelector('.js-column-dropdown');
      if(!btn || !dropdown || !this.table){ return; }

      const headers = Array.from(this.table.querySelectorAll('thead th[data-col-index]'));
      if(!headers.length){ return; }

      // Load saved hidden columns
      const saved = this._loadColumnState();
      const hiddenSet = new Set(saved.hidden || []);

      // Build dropdown checkboxes
      headers.forEach(th => {
        const idx = Number(th.dataset.colIndex);
        const label = (th.dataset.colLabel || th.textContent).replace(/[↕↑↓]/g,'').trim();
        const row = document.createElement('label');
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = !hiddenSet.has(idx);
        cb.dataset.colIdx = idx;
        row.appendChild(cb);
        row.appendChild(document.createTextNode(label));
        dropdown.appendChild(row);
        cb.addEventListener('change', () => {
          this._toggleColumn(idx, cb.checked);
          this._saveColumnState();
        });
      });

      // Apply saved hidden state
      hiddenSet.forEach(idx => this._toggleColumn(idx, false));

      // Toggle dropdown open/close
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = dropdown.style.display !== 'none';
        dropdown.style.display = isOpen ? 'none' : '';
      });

      // Close on outside click
      document.addEventListener('click', (e) => {
        if(!dropdown.contains(e.target) && e.target !== btn){
          dropdown.style.display = 'none';
        }
      });
    }

    _toggleColumn(colIndex, visible){
      const cls = 'col-hidden';
      // Toggle header
      const th = this.table.querySelector('thead th[data-col-index="' + colIndex + '"]');
      if(th){ th.classList.toggle(cls, !visible); }
      // Toggle all body cells
      this.table.querySelectorAll('tbody td[data-col-index="' + colIndex + '"]').forEach(td => {
        td.classList.toggle(cls, !visible);
      });
    }

    _loadColumnState(){
      try {
        return JSON.parse(localStorage.getItem(this._storageKey + '_vis')) || {};
      } catch(e){ return {}; }
    }

    _saveColumnState(){
      const hidden = [];
      this.card.querySelectorAll('.js-column-dropdown input[type="checkbox"]').forEach(cb => {
        if(!cb.checked){ hidden.push(Number(cb.dataset.colIdx)); }
      });
      try {
        localStorage.setItem(this._storageKey + '_vis', JSON.stringify({ hidden }));
      } catch(e){}
    }

    /* ── Column Drag Reorder ── */
    _attachColumnReorder(){
      if(!this.table){ return; }
      const headers = Array.from(this.table.querySelectorAll('thead th[data-col-index]'));
      if(headers.length < 2){ return; }

      let dragSrcIdx = null;

      headers.forEach(th => {
        th.setAttribute('draggable', 'true');

        th.addEventListener('dragstart', (e) => {
          dragSrcIdx = Number(th.dataset.colIndex);
          th.classList.add('dragging');
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', dragSrcIdx);
        });

        th.addEventListener('dragend', () => {
          th.classList.remove('dragging');
          headers.forEach(h => h.classList.remove('drag-over'));
        });

        th.addEventListener('dragover', (e) => {
          e.preventDefault();
          e.dataTransfer.dropEffect = 'move';
          headers.forEach(h => h.classList.remove('drag-over'));
          th.classList.add('drag-over');
        });

        th.addEventListener('dragleave', () => {
          th.classList.remove('drag-over');
        });

        th.addEventListener('drop', (e) => {
          e.preventDefault();
          th.classList.remove('drag-over');
          const targetIdx = Number(th.dataset.colIndex);
          if(dragSrcIdx === null || dragSrcIdx === targetIdx){ return; }
          this._reorderColumns(dragSrcIdx, targetIdx);
          this._saveColumnOrder();
          dragSrcIdx = null;
        });
      });

      // Apply saved order on load
      const savedOrder = this._loadColumnOrder();
      if(savedOrder && savedOrder.length){
        this._applyColumnOrder(savedOrder);
      }
    }

    _reorderColumns(fromIdx, toIdx){
      const thead = this.table.querySelector('thead tr');
      const ths = Array.from(thead.querySelectorAll('th'));
      const fromPos = ths.findIndex(th => Number(th.dataset.colIndex) === fromIdx);
      const toPos = ths.findIndex(th => Number(th.dataset.colIndex) === toIdx);
      if(fromPos < 0 || toPos < 0){ return; }

      // Reorder headers
      const movedTh = ths[fromPos];
      thead.removeChild(movedTh);
      const targetTh = thead.querySelectorAll('th')[toPos > fromPos ? toPos : toPos];
      if(toPos >= ths.length - 1 && toPos > fromPos){
        thead.appendChild(movedTh);
      } else {
        thead.insertBefore(movedTh, targetTh);
      }

      // Reorder body cells in each row
      Array.from(this.table.querySelectorAll('tbody tr')).forEach(tr => {
        const tds = Array.from(tr.querySelectorAll('td'));
        const movedTd = tds[fromPos];
        if(!movedTd){ return; }
        tr.removeChild(movedTd);
        const targetTd = tr.querySelectorAll('td')[toPos > fromPos ? toPos : toPos];
        if(toPos >= tds.length - 1 && toPos > fromPos){
          tr.appendChild(movedTd);
        } else {
          tr.insertBefore(movedTd, targetTd);
        }
      });

      // Update sort indices to match new visual order
      this._updateSortIndices();
    }

    _applyColumnOrder(order){
      const thead = this.table.querySelector('thead tr');
      const currentThs = Array.from(thead.querySelectorAll('th'));
      const thMap = {};
      currentThs.forEach(th => { thMap[Number(th.dataset.colIndex)] = th; });

      // Reorder headers
      order.forEach(colIdx => {
        const th = thMap[colIdx];
        if(th){ thead.appendChild(th); }
      });
      // Append any remaining columns not in saved order
      currentThs.forEach(th => {
        if(!order.includes(Number(th.dataset.colIndex))){
          thead.appendChild(th);
        }
      });

      // Reorder body cells
      Array.from(this.table.querySelectorAll('tbody tr')).forEach(tr => {
        const tds = Array.from(tr.querySelectorAll('td'));
        const tdMap = {};
        tds.forEach(td => { tdMap[Number(td.dataset.colIndex)] = td; });
        order.forEach(colIdx => {
          const td = tdMap[colIdx];
          if(td){ tr.appendChild(td); }
        });
        tds.forEach(td => {
          if(!order.includes(Number(td.dataset.colIndex))){
            tr.appendChild(td);
          }
        });
      });

      this._updateSortIndices();
    }

    _updateSortIndices(){
      const ths = Array.from(this.table.querySelectorAll('thead th'));
      ths.forEach((th, visualIdx) => {
        const btn = th.querySelector('.table-sort');
        if(btn){ btn.dataset.sortIndex = visualIdx; }
      });
      this.sortButtons = Array.from(this.card.querySelectorAll('.table-sort'));
    }

    _loadColumnOrder(){
      try {
        return JSON.parse(localStorage.getItem(this._storageKey + '_order')) || null;
      } catch(e){ return null; }
    }

    _saveColumnOrder(){
      const order = Array.from(this.table.querySelectorAll('thead th[data-col-index]'))
        .map(th => Number(th.dataset.colIndex));
      try {
        localStorage.setItem(this._storageKey + '_order', JSON.stringify(order));
      } catch(e){}
    }

    /* ── Column Resize ── */
    _attachColumnResize(){
      if(!this.table){ return; }
      const headers = Array.from(this.table.querySelectorAll('thead th[data-col-index]'));
      if(!headers.length){ return; }

      // Set table to fixed layout so widths are respected
      this.table.style.tableLayout = 'fixed';

      // Set initial widths from current rendered sizes before switching to fixed
      headers.forEach(th => {
        if(!th.style.width){
          th.style.width = th.offsetWidth + 'px';
        }
      });

      // Add resize handles
      headers.forEach(th => {
        const handle = document.createElement('span');
        handle.className = 'col-resize-handle';
        th.style.position = 'relative';
        th.appendChild(handle);

        let startX, startW;

        const onMouseMove = (e) => {
          const diff = e.clientX - startX;
          const newW = Math.max(40, startW + diff);
          th.style.width = newW + 'px';
        };

        const onMouseUp = () => {
          document.removeEventListener('mousemove', onMouseMove);
          document.removeEventListener('mouseup', onMouseUp);
          document.body.style.cursor = '';
          document.body.style.userSelect = '';
          this._saveColumnWidths();
        };

        handle.addEventListener('mousedown', (e) => {
          e.preventDefault();
          e.stopPropagation();
          startX = e.clientX;
          startW = th.offsetWidth;
          document.body.style.cursor = 'col-resize';
          document.body.style.userSelect = 'none';
          document.addEventListener('mousemove', onMouseMove);
          document.addEventListener('mouseup', onMouseUp);
        });
      });

      // Apply saved widths
      const saved = this._loadColumnWidths();
      if(saved){
        headers.forEach(th => {
          const idx = Number(th.dataset.colIndex);
          if(saved[idx] !== undefined){
            th.style.width = saved[idx] + 'px';
          }
        });
      }
    }

    _saveColumnWidths(){
      const widths = {};
      this.table.querySelectorAll('thead th[data-col-index]').forEach(th => {
        widths[Number(th.dataset.colIndex)] = th.offsetWidth;
      });
      try {
        localStorage.setItem(this._storageKey + '_widths', JSON.stringify(widths));
      } catch(e){}
    }

    _loadColumnWidths(){
      try {
        return JSON.parse(localStorage.getItem(this._storageKey + '_widths')) || null;
      } catch(e){ return null; }
    }

    /* ── Sticky Header (JS-based) ── */
    _attachStickyHeader(){
      if(!this.table){ return; }
      const thead = this.table.querySelector('thead');
      if(!thead){ return; }

      // Compute sticky top: below topbar + floating buttons (Filters / AI)
      const cssTopbar = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--topbar-h')) || 80;
      // The floating filter button sits at topbar + 16px and is ~42px tall
      const topbarH = cssTopbar + 16 + 42 + 8; // topbar + gap + button + padding
      const scrollContainer = this.table.closest('.table-scroll');

      let clone = null;

      const sync = () => {
        const scrollRect = scrollContainer ? scrollContainer.getBoundingClientRect() : this.table.getBoundingClientRect();
        const theadRect = thead.getBoundingClientRect();
        const tableRect = this.table.getBoundingClientRect();

        // Show clone when original thead scrolls above the topbar
        const needsClone = theadRect.top < topbarH && tableRect.bottom > topbarH + theadRect.height;

        if(needsClone && !clone){
          clone = thead.cloneNode(true);
          clone.classList.add('js-sticky-clone');
          // Match column widths
          const origThs = thead.querySelectorAll('th');
          const cloneThs = clone.querySelectorAll('th');
          origThs.forEach((th, i) => {
            if(cloneThs[i]){
              cloneThs[i].style.width = th.offsetWidth + 'px';
              cloneThs[i].style.minWidth = th.offsetWidth + 'px';
              cloneThs[i].style.maxWidth = th.offsetWidth + 'px';
            }
          });
          // Style the clone table wrapper
          const wrapper = document.createElement('table');
          wrapper.className = this.table.className;
          wrapper.style.cssText = 'position:fixed;top:' + topbarH + 'px;z-index:40;table-layout:fixed;border-collapse:separate;border-spacing:0;box-shadow:0 2px 8px rgba(0,0,0,.1);';
          wrapper.style.left = scrollRect.left + 'px';
          wrapper.style.width = scrollContainer ? scrollContainer.clientWidth + 'px' : tableRect.width + 'px';
          wrapper.appendChild(clone);
          document.body.appendChild(wrapper);
          this._stickyWrapper = wrapper;
        } else if(needsClone && clone){
          // Update horizontal position (in case of horizontal scroll)
          this._stickyWrapper.style.left = scrollRect.left + 'px';
          this._stickyWrapper.style.width = scrollContainer ? scrollContainer.clientWidth + 'px' : tableRect.width + 'px';
          // Sync scroll position
          if(scrollContainer){
            this._stickyWrapper.style.transform = 'translateX(-' + scrollContainer.scrollLeft + 'px)';
            this._stickyWrapper.style.clip = 'rect(0, ' + scrollContainer.clientWidth + 'px, auto, 0)';
          }
        } else if(!needsClone && clone){
          this._stickyWrapper.remove();
          clone = null;
          this._stickyWrapper = null;
        }
      };

      window.addEventListener('scroll', sync, { passive: true });
      if(scrollContainer){
        scrollContainer.addEventListener('scroll', sync, { passive: true });
      }
      window.addEventListener('resize', sync, { passive: true });
    }
  }

  function initDrillTables(){
    const cards = document.querySelectorAll('[data-drill-table="default"]');
    cards.forEach(card => {
      const controller = new DrillTableController(card);
      controller.init();
    });
  }

  document.addEventListener('DOMContentLoaded', initDrillTables);
})();
