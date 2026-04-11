// Filter Panel JavaScript - Reusable filter panel logic
// This file provides all functionality for the Olympus filter panel component
// Usage: Include this file after your page content and ensure filter_action_url variable is set

(function(){
    const filterToggle = document.getElementById('filterToggle');
    const filterPane = document.getElementById('filterPane');
    const filterClose = document.getElementById('filterClose');
    const applyBtn = document.getElementById('applyFilters');
    const clearBtn = document.getElementById('clearFilters');

    function setFilter(open){
        if(!filterPane) return;
        filterPane.classList.toggle('open', open);
        filterPane.setAttribute('aria-hidden', !open);
        document.documentElement.classList.toggle('filter-open', open);
        const mainEl = document.querySelector('.main');
        if(mainEl) mainEl.classList.toggle('filter-open', open);
        const chartsContainer = document.querySelector('.charts-container');
        if(chartsContainer) chartsContainer.classList.toggle('filter-open', open);
        const propertyTableParent = document.querySelector('div[style*="width:100%"]');
        if(propertyTableParent) propertyTableParent.classList.toggle('filter-open', open);
        const financialContainer = document.querySelector('.financial-container');
        if(financialContainer) financialContainer.classList.toggle('filter-open', open);
        const analyticsContainer = document.querySelector('.analytics-container');
        if(analyticsContainer) analyticsContainer.classList.toggle('filter-open', open);
    }

    if(filterToggle){ filterToggle.addEventListener('click', e=>{ e.stopPropagation(); setFilter(!filterPane.classList.contains('open')); }); }
    if(filterClose){ filterClose.addEventListener('click', e=>{ e.stopPropagation(); setFilter(false); }); }

    // Close on Escape
    document.addEventListener('keydown', function(e){ if(e.key==='Escape'){ if(filterPane && filterPane.classList.contains('open')) setFilter(false) } });

    // Multi-select chips rendering and removal
    function renderChips(selectEl, chipsContainerId){
        const container = document.getElementById(chipsContainerId);
        if(!container || !selectEl) return;
        container.innerHTML = '';
        const selected = Array.from(selectEl.selectedOptions);
        selected.forEach(opt => {
            const chip = document.createElement('div');
            chip.className = 'filter-chip';
            chip.innerHTML = `<span>${opt.textContent}</span><button type="button" class="filter-chip-remove" data-value="${opt.value}" aria-label="Remove ${opt.textContent}">\u00d7</button>`;
            container.appendChild(chip);
            const removeBtn = chip.querySelector('.filter-chip-remove');
            removeBtn.addEventListener('click', function(ev){
                ev.stopPropagation();
                ev.preventDefault();
                opt.selected = false;

                // Also uncheck the corresponding radio button
                const radio = document.querySelector(`input[type="radio"][value="${CSS.escape(opt.value)}"]`);
                if(radio) radio.checked = false;
                // Also uncheck checkboxes (for investor/regional/community)
                const checkbox = document.querySelector(`input[type="checkbox"][value="${CSS.escape(opt.value)}"]`);
                if(checkbox) checkbox.checked = false;

                const dropdownMap = {
                    'monthChips': 'monthDropdownToggle',
                    'investorChips': 'investorDropdownToggle',
                    'regionalChips': 'regionalDropdownToggle',
                    'communityChips': 'communityDropdownToggle'
                };

                const toggleId = dropdownMap[chipsContainerId];
                if(toggleId) {
                    const toggle = document.getElementById(toggleId);
                    if(toggle) {
                        const selectedOptions = Array.from(selectEl.selectedOptions);
                        if (selectedOptions.length === 0) {
                            const placeholderText = chipsContainerId.includes('month') ? 'Select a month...' :
                                                   chipsContainerId.includes('investor') ? 'Select investors...' :
                                                   chipsContainerId.includes('regional') ? 'Select regional managers...' :
                                                   chipsContainerId.includes('community') ? 'Select communities...' :
                                                   'Select...';
                            toggle.innerHTML = `<span class="placeholder">${placeholderText}</span>`;
                        } else if (selectedOptions.length === 1) {
                            toggle.innerHTML = `<span class="selected-count">${selectedOptions[0].textContent}</span>`;
                        } else {
                            toggle.innerHTML = `<span class="selected-count">${selectedOptions.length} selected</span>`;
                        }
                    }
                }

                selectEl.dispatchEvent(new Event('change'));
            });
        });
    }

    // Custom dropdown with checkboxes functionality (used for multi-select dropdowns)
    function initCustomDropdown(toggleId, menuId, selectId, chipsId, searchInputId) {
        const toggle = document.getElementById(toggleId);
        const menu = document.getElementById(menuId);
        const select = document.getElementById(selectId);
        const searchInput = document.getElementById(searchInputId);

        if (!toggle || !menu || !select) return;

        // Toggle dropdown
        toggle.addEventListener('click', function(e) {
            e.stopPropagation();
            const isOpen = menu.classList.contains('open');

            // Close all other dropdowns
            document.querySelectorAll('.dropdown-menu.open').forEach(m => {
                if (m !== menu) {
                    m.classList.remove('open');
                    m.previousElementSibling.classList.remove('open');
                }
            });

            menu.classList.toggle('open');
            toggle.classList.toggle('open');

            if (!isOpen && searchInput) {
                setTimeout(() => searchInput.focus(), 100);
            }
        });

        // Handle checkbox changes
        const checkboxes = menu.querySelectorAll('input[type="checkbox"]');
        checkboxes.forEach(checkbox => {
            checkbox.addEventListener('change', function() {
                const option = select.querySelector(`option[value="${this.value}"]`);
                if (option) {
                    option.selected = this.checked;
                }

                updateToggleText();
                renderChips(select, chipsId);
            });

            const label = checkbox.nextElementSibling;
            if (label) {
                label.addEventListener('click', function(e) {
                    e.preventDefault();
                    checkbox.checked = !checkbox.checked;
                    checkbox.dispatchEvent(new Event('change'));
                });
            }
        });

        // Search functionality
        if (searchInput) {
            searchInput.addEventListener('input', function() {
                const searchTerm = this.value.toLowerCase();
                const items = menu.querySelectorAll('.dropdown-menu-item');

                items.forEach(item => {
                    const label = item.querySelector('label');
                    if (label) {
                        const text = label.textContent.toLowerCase();
                        item.style.display = text.includes(searchTerm) ? 'flex' : 'none';
                    }
                });
            });

            searchInput.addEventListener('click', function(e) {
                e.stopPropagation();
            });
        }

        // Update toggle button text based on selections
        function updateToggleText() {
            const selectedOptions = Array.from(select.selectedOptions);
            const placeholder = toggle.querySelector('.placeholder');

            if (selectedOptions.length === 0) {
                toggle.innerHTML = `<span class="placeholder">${placeholder ? placeholder.textContent : 'Select...'}</span>`;
                toggle.innerHTML += '<span></span>';
            } else if (selectedOptions.length === 1) {
                toggle.innerHTML = `<span class="selected-count">${selectedOptions[0].textContent}</span>`;
                toggle.innerHTML += '<span></span>';
            } else {
                toggle.innerHTML = `<span class="selected-count">${selectedOptions.length} selected</span>`;
                toggle.innerHTML += '<span></span>';
            }
        }

        // Initialize toggle text
        updateToggleText();

        // Sync checkboxes with select element (for pre-selected values)
        Array.from(select.selectedOptions).forEach(option => {
            const checkbox = menu.querySelector(`input[value="${option.value}"]`);
            if (checkbox) {
                checkbox.checked = true;
            }
        });

        // Update chips on change
        select.addEventListener('change', function() {
            updateToggleText();
            renderChips(select, chipsId);
        });

        return { toggle, menu, select, updateToggleText };
    }

    // Single-select month dropdown
    function initMonthDropdown() {
        const toggle = document.getElementById('monthDropdownToggle');
        const menu = document.getElementById('monthDropdownMenu');
        const select = document.getElementById('filterPeriodMonth');
        const searchInput = document.getElementById('monthSearchInput');

        if (!toggle || !menu || !select) return;

        // Toggle dropdown
        toggle.addEventListener('click', function(e) {
            e.stopPropagation();
            const isOpen = menu.classList.contains('open');

            document.querySelectorAll('.dropdown-menu.open').forEach(m => {
                if (m !== menu) {
                    m.classList.remove('open');
                    m.previousElementSibling.classList.remove('open');
                }
            });

            menu.classList.toggle('open');
            toggle.classList.toggle('open');

            if (!isOpen && searchInput) {
                setTimeout(() => searchInput.focus(), 100);
            }
        });

        // Handle radio button changes (single select)
        const radios = menu.querySelectorAll('input[type="radio"]');
        radios.forEach(radio => {
            radio.addEventListener('change', function() {
                // Deselect all options first
                Array.from(select.options).forEach(opt => opt.selected = false);
                // Select the matching option
                const option = select.querySelector(`option[value="${this.value}"]`);
                if (option) {
                    option.selected = true;
                }

                updateToggleText();
                renderChips(select, 'monthChips');

                // Close dropdown after selection
                menu.classList.remove('open');
                toggle.classList.remove('open');

                // Refresh community dropdown for selected month
                _refreshCommunitiesForMonth(this.value);
            });

            const label = radio.nextElementSibling;
            if (label) {
                label.addEventListener('click', function(e) {
                    e.preventDefault();
                    radio.checked = true;
                    radio.dispatchEvent(new Event('change'));
                });
            }
        });

        // Search functionality
        if (searchInput) {
            searchInput.addEventListener('input', function() {
                const searchTerm = this.value.toLowerCase();
                const items = menu.querySelectorAll('.dropdown-menu-item');

                items.forEach(item => {
                    const label = item.querySelector('label');
                    if (label) {
                        const text = label.textContent.toLowerCase();
                        item.style.display = text.includes(searchTerm) ? 'flex' : 'none';
                    }
                });
            });

            searchInput.addEventListener('click', function(e) {
                e.stopPropagation();
            });
        }

        function updateToggleText() {
            const selectedOptions = Array.from(select.selectedOptions);

            if (selectedOptions.length === 0) {
                toggle.innerHTML = `<span class="placeholder">Select a month...</span>`;
                toggle.innerHTML += '<span></span>';
            } else {
                toggle.innerHTML = `<span class="selected-count">${selectedOptions[0].textContent}</span>`;
                toggle.innerHTML += '<span></span>';
            }
        }

        // Initialize toggle text
        updateToggleText();

        // Sync radio buttons with select element (for pre-selected values)
        Array.from(select.selectedOptions).forEach(option => {
            const radio = menu.querySelector(`input[type="radio"][value="${option.value}"]`);
            if (radio) {
                radio.checked = true;
            }
        });

        // Update chips on change
        select.addEventListener('change', function() {
            updateToggleText();
            renderChips(select, 'monthChips');
        });

        return { toggle, menu, select, updateToggleText };
    }

    // Initialize month dropdown (single select)
    const monthDropdown = initMonthDropdown();

    // Initialize custom dropdowns for other filters (multi-select)
    const investorDropdown = initCustomDropdown('investorDropdownToggle', 'investorDropdownMenu', 'filterInvestor', 'investorChips', 'investorSearchInput');
    const regionalDropdown = initCustomDropdown('regionalDropdownToggle', 'regionalDropdownMenu', 'filterRegional', 'regionalChips', 'regionalSearchInput');
    const communityDropdown = initCustomDropdown('communityDropdownToggle', 'communityDropdownMenu', 'filterCommunity', 'communityChips', 'communitySearchInput');

    // Add Select All / Clear All functionality (only for multi-select dropdowns)
    document.querySelectorAll('.select-all-btn').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const dropdown = this.dataset.dropdown;
            const menu = document.getElementById(`${dropdown}DropdownMenu`);

            let select;
            if (dropdown === 'investor') {
                select = document.getElementById('filterInvestor');
            } else if (dropdown === 'regional') {
                select = document.getElementById('filterRegional');
            } else if (dropdown === 'community') {
                select = document.getElementById('filterCommunity');
            }

            if (menu && select) {
                const checkboxes = menu.querySelectorAll('.dropdown-menu-item:not([style*="display: none"]) input[type="checkbox"]');
                checkboxes.forEach(cb => {
                    cb.checked = true;
                    const option = select.querySelector(`option[value="${cb.value}"]`);
                    if (option) option.selected = true;
                });

                const dropdowns = {
                    investor: investorDropdown,
                    regional: regionalDropdown,
                    community: communityDropdown
                };
                if (dropdowns[dropdown]) dropdowns[dropdown].updateToggleText();
                renderChips(select, `${dropdown}Chips`);
            }
        });
    });

    document.querySelectorAll('.clear-all-btn').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const dropdown = this.dataset.dropdown;
            const menu = document.getElementById(`${dropdown}DropdownMenu`);

            let select;
            if (dropdown === 'investor') {
                select = document.getElementById('filterInvestor');
            } else if (dropdown === 'regional') {
                select = document.getElementById('filterRegional');
            } else if (dropdown === 'community') {
                select = document.getElementById('filterCommunity');
            }

            if (menu && select) {
                const checkboxes = menu.querySelectorAll('input[type="checkbox"]');
                checkboxes.forEach(cb => {
                    cb.checked = false;
                    const option = select.querySelector(`option[value="${cb.value}"]`);
                    if (option) option.selected = false;
                });

                const dropdowns = {
                    investor: investorDropdown,
                    regional: regionalDropdown,
                    community: communityDropdown
                };
                if (dropdowns[dropdown]) dropdowns[dropdown].updateToggleText();
                renderChips(select, `${dropdown}Chips`);
            }
        });
    });

    // Close dropdowns when clicking outside
    document.addEventListener('click', function(e) {
        if (!e.target.closest('.custom-dropdown')) {
            document.querySelectorAll('.dropdown-menu.open').forEach(menu => {
                menu.classList.remove('open');
                const toggle = menu.previousElementSibling;
                if (toggle) toggle.classList.remove('open');
            });
        }
    });

    // Render initial chips for month
    if (monthDropdown) {
        const monthSelect = document.getElementById('filterPeriodMonth');
        if (monthSelect) renderChips(monthSelect, 'monthChips');
    }

    // Refresh community dropdown based on active properties for the selected month
    function _refreshCommunitiesForMonth(monthVal) {
        if (!monthVal) return;
        const commSelect = document.getElementById('filterCommunity');
        const commMenu = document.getElementById('communityDropdownMenu');
        const commToggle = document.getElementById('communityDropdownToggle');
        if (!commSelect || !commMenu) return;

        fetch('/api/active-communities/?period_month=' + encodeURIComponent(monthVal))
            .then(r => r.json())
            .then(data => {
                const communities = data.communities || [];
                const prevSelected = new Set(Array.from(commSelect.selectedOptions).map(o => o.value));

                // Rebuild hidden select
                commSelect.innerHTML = '';
                communities.forEach(name => {
                    const opt = document.createElement('option');
                    opt.value = name;
                    opt.textContent = name;
                    if (prevSelected.has(name)) opt.selected = true;
                    commSelect.appendChild(opt);
                });

                // Rebuild checkbox items in dropdown menu
                const itemsContainer = commMenu.querySelector('#communityDropdownItems') || commMenu;
                // Remove old items
                itemsContainer.querySelectorAll('.dropdown-menu-item').forEach(el => el.remove());

                const fragment = document.createDocumentFragment();
                communities.forEach((name, idx) => {
                    const item = document.createElement('div');
                    item.className = 'dropdown-menu-item';
                    const cb = document.createElement('input');
                    cb.type = 'checkbox';
                    cb.id = 'community-' + (idx + 1);
                    cb.name = 'community';
                    cb.value = name;
                    if (prevSelected.has(name)) cb.checked = true;
                    const label = document.createElement('label');
                    label.htmlFor = cb.id;
                    label.textContent = name;
                    item.appendChild(cb);
                    item.appendChild(label);
                    fragment.appendChild(item);

                    cb.addEventListener('change', function() {
                        const option = commSelect.querySelector(`option[value="${this.value}"]`);
                        if (option) option.selected = this.checked;
                        if (communityDropdown) communityDropdown.updateToggleText();
                        renderChips(commSelect, 'communityChips');
                    });
                    label.addEventListener('click', function(e) {
                        e.preventDefault();
                        cb.checked = !cb.checked;
                        cb.dispatchEvent(new Event('change'));
                    });
                });
                itemsContainer.appendChild(fragment);

                // Update toggle text and chips
                if (communityDropdown) communityDropdown.updateToggleText();
                renderChips(commSelect, 'communityChips');
            })
            .catch(err => console.warn('Community refresh failed:', err));
    }

    // Shared function for Apply filter logic
    function applyFilters() {
        const loadingOverlay = document.getElementById('loadingOverlay');
        if(loadingOverlay) loadingOverlay.style.display = 'flex';

        const params = new URLSearchParams(window.location.search);

        const periodMonthSel = document.getElementById('filterPeriodMonth');
        const periodMonth = periodMonthSel && periodMonthSel.selectedOptions.length > 0 ? periodMonthSel.selectedOptions[0].value : '';

        const investorSel = document.getElementById('filterInvestor');
        const investors = investorSel ? Array.from(investorSel.selectedOptions).map(opt => opt.value) : [];

        const regionalSel = document.getElementById('filterRegional');
        const regionals = regionalSel ? Array.from(regionalSel.selectedOptions).map(opt => opt.value) : [];

        const communitySel = document.getElementById('filterCommunity');
        const communities = communitySel ? Array.from(communitySel.selectedOptions).map(opt => opt.value) : [];

        // Clear old filters
        params.delete('period'); params.delete('period_mode'); params.delete('period_year'); params.delete('period_quarter'); params.delete('period_month'); params.delete('investor'); params.delete('regional_manager'); params.delete('community');

        // Set period mode to month always
        params.set('period_mode', 'month');

        if(periodMonth) {
            params.set('period_month', periodMonth);
            params.set('period', periodMonth);
        }

        investors.forEach(inv => { if(inv) params.append('investor', inv); });
        regionals.forEach(rm => { if(rm) params.append('regional_manager', rm); });
        communities.forEach(comm => { if(comm) params.append('community', comm); });

        const actionUrl = window.filterActionUrl || window.location.pathname;

        if (actionUrl.includes('/analytics/query/')) {
            if (window.triggerAnalytics && typeof window.triggerAnalytics === 'function') {
                setFilter(false);
                window.triggerAnalytics();
                if(loadingOverlay) loadingOverlay.style.display = 'none';
            } else {
                const analyticsForm = document.getElementById('analyticsForm');
                if (analyticsForm) {
                    setFilter(false);
                    analyticsForm.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
                    if(loadingOverlay) loadingOverlay.style.display = 'none';
                } else {
                    alert('Analytics form not found. Please use the Analyze Data button.');
                    if(loadingOverlay) loadingOverlay.style.display = 'none';
                }
            }
        } else {
            window.location.href = actionUrl + '?' + params.toString();
        }
    }

    // Shared function for Clear filter logic
    function clearFilters() {
        const loadingOverlay = document.getElementById('loadingOverlay');
        if(loadingOverlay) loadingOverlay.style.display = 'flex';

        const params = new URLSearchParams(window.location.search);
        params.delete('period');
        params.delete('period_mode');
        params.delete('period_year');
        params.delete('period_quarter');
        params.delete('period_month');
        params.delete('investor');
        params.delete('regional_manager');
        params.delete('community');

        const actionUrl = window.filterActionUrl || window.location.pathname;
        window.location.href = actionUrl + '?' + params.toString();
    }

    // Bind Apply/Clear buttons
    if(applyBtn){ applyBtn.addEventListener('click', applyFilters); }
    if(clearBtn){ clearBtn.addEventListener('click', clearFilters); }

    const applyBtnTop = document.getElementById('applyFiltersTop');
    if(applyBtnTop){ applyBtnTop.addEventListener('click', applyFilters); }

    const clearBtnTop = document.getElementById('clearFiltersTop');
    if(clearBtnTop){ clearBtnTop.addEventListener('click', clearFilters); }

    // Clicking outside filter pane should close it
    document.addEventListener('click', function(e){
        if(!filterPane) return;
        if(filterPane.classList.contains('open')){
            if(e.target && (e.target.classList && (e.target.classList.contains('filter-chip-remove') || e.target.closest('.filter-chip')))){
                return;
            }
            const isClickInsidePane = filterPane.contains(e.target);
            const isClickOnToggle = filterToggle && filterToggle.contains(e.target);
            if(!isClickInsidePane && !isClickOnToggle){
                setFilter(false);
            }
        }
    });

    // Expose functions globally for external use
    window.OlympusFilterPanel = {
        applyFilters: applyFilters,
        clearFilters: clearFilters,
        renderChips: renderChips
    };
})();
