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
    }

    init(){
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
