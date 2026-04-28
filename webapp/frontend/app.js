document.addEventListener('DOMContentLoaded', () => {
    const dropZone = document.getElementById('drop-zone');
    const fileInput = document.getElementById('file-input');

    const uploadSection = document.getElementById('upload-section');
    const processingSection = document.getElementById('processing-section');
    const resultsSection = document.getElementById('results-section');

    const globalProgress = document.getElementById('global-progress');
    const globalStatus = document.getElementById('global-status');
    const sheetStatusesContainer = document.getElementById('sheet-statuses');

    const downloadBtn = document.getElementById('download-btn');
    const resetBtn = document.getElementById('reset-btn');
    const resultSummary = document.getElementById('result-summary');

    let currentTaskId = null;
    let pollInterval = null;

    // Drag and Drop Events
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {
        dropZone.addEventListener(eventName, preventDefaults, false);
    });

    function preventDefaults(e) {
        e.preventDefault();
        e.stopPropagation();
    }

    ['dragenter', 'dragover'].forEach(eventName => {
        dropZone.addEventListener(eventName, () => dropZone.classList.add('drag-over'), false);
    });

    ['dragleave', 'drop'].forEach(eventName => {
        dropZone.addEventListener(eventName, () => dropZone.classList.remove('drag-over'), false);
    });

    dropZone.addEventListener('drop', handleDrop, false);
    dropZone.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', handleFileSelect);

    function handleDrop(e) {
        const dt = e.dataTransfer;
        const files = dt.files;
        handleFiles(files);
    }

    function handleFileSelect(e) {
        const files = e.target.files;
        handleFiles(files);
    }

    function handleFiles(files) {
        if (files.length === 0) return;
        const file = files[0];

        if (!file.name.endsWith('.xlsx') && !file.name.endsWith('.xls')) {
            alert('Please upload an Excel file (.xlsx or .xls)');
            return;
        }

        uploadFile(file);
    }

    async function uploadFile(file) {
        const formData = new FormData();
        formData.append('file', file);

        try {
            uploadSection.classList.add('hidden');
            processingSection.classList.remove('hidden');

            // Re-initialize UI
            sheetStatusesContainer.innerHTML = '';
            globalProgress.style.width = '0%';
            globalStatus.textContent = 'Uploading...';

            const response = await fetch('/api/upload', {
                method: 'POST',
                body: formData
            });

            const data = await response.json();

            if (response.ok) {
                currentTaskId = data.task_id;
                startPolling(currentTaskId);
            } else {
                throw new Error(data.detail || 'Upload failed');
            }
        } catch (error) {
            alert('Error: ' + error.message);
            resetUI();
        }
    }

    function startPolling(taskId) {
        globalStatus.textContent = 'Processing';
        pollInterval = setInterval(async () => {
            try {
                const response = await fetch(`/api/status/${taskId}`);
                const data = await response.json();
                updateProgressUI(data);

                if (data.status === 'completed' || data.status === 'failed') {
                    clearInterval(pollInterval);
                    if (data.status === 'completed') {
                        showResults(data);
                    } else {
                        alert('Processing failed: ' + data.error);
                        resetUI();
                    }
                }
            } catch (error) {
                console.error("Polling error", error);
            }
        }, 1000); // Poll every second
    }

    function updateProgressUI(data) {
        // Update global progress
        let totalItems = 0;
        let processedItems = 0;

        // Render sheets
        for (const [sheetName, sp] of Object.entries(data.sheets || {})) {
            totalItems += sp.total;
            processedItems += sp.processed;

            let card = document.getElementById(`sheet-${sheetName}`);
            if (!card) {
                // Create card
                card = document.createElement('div');
                card.id = `sheet-${sheetName}`;
                card.className = 'sheet-card';
                card.innerHTML = `
                    <h4>${sheetName}</h4>
                    <div class="sheet-status" id="status-${sheetName}">Pending</div>
                    <div class="sheet-progress-bg">
                        <div class="sheet-progress-fill" id="fill-${sheetName}"></div>
                    </div>
                `;
                sheetStatusesContainer.appendChild(card);
            }

            const statusEl = document.getElementById(`status-${sheetName}`);
            const fillEl = document.getElementById(`fill-${sheetName}`);

            let percent = sp.total > 0 ? (sp.processed / sp.total) * 100 : 0;
            fillEl.style.width = `${percent}%`;

            if (sp.status === 'completed') {
                statusEl.textContent = 'Completed';
                card.classList.add('complete');
            } else if (sp.status === 'processing') {
                statusEl.textContent = `Processing (${sp.processed}/${sp.total})`;
            } else {
                statusEl.textContent = sp.status;
            }
        }

        const globalPercent = totalItems > 0 ? (processedItems / totalItems) * 100 : 0;
        globalProgress.style.width = `${globalPercent}%`;
    }

    function showResults(data) {
        processingSection.classList.add('hidden');
        resultsSection.classList.remove('hidden');

        // Calculate totals
        let totalProcessed = 0;
        let sheetCount = 0;
        for (const sheet of Object.values(data.sheets || {})) {
            totalProcessed += sheet.processed;
            sheetCount++;
        }

        resultSummary.textContent = `Successfully processed ${totalProcessed} transactions across ${sheetCount} chains.`;
    }

    downloadBtn.addEventListener('click', () => {
        if (currentTaskId) {
            window.location.href = `/api/download/${currentTaskId}`;
        }
    });

    resetBtn.addEventListener('click', resetUI);

    function resetUI() {
        uploadSection.classList.remove('hidden');
        processingSection.classList.add('hidden');
        resultsSection.classList.add('hidden');
        fileInput.value = '';
        currentTaskId = null;
        if (pollInterval) clearInterval(pollInterval);
    }
});
