document.addEventListener('DOMContentLoaded', () => {
    const refreshBtn = document.getElementById('refreshBtn');
    const logGrid = document.getElementById('logGrid');
    const modal = document.getElementById('imageModal');
    const modalImg = document.getElementById('modalImage');
    const captionText = document.getElementById('modalCaption');
    const closeModalBtn = document.getElementById('closeModal');

    // Fetch and render logs
    async function fetchLogs() {
        try {
            refreshBtn.textContent = "Refreshing...";
            const res = await fetch('/api/logs?limit=50');
            const data = await res.json();
            renderLogs(data.logs);
        } catch (error) {
            console.error("Failed to fetch logs:", error);
        } finally {
            refreshBtn.textContent = "Refresh Logs";
        }
    }

    function renderLogs(logs) {
        logGrid.innerHTML = ''; // Clear current
        logs.forEach(log => {
            const card = document.createElement('div');
            card.className = 'log-card';
            
            const time = new Date(log.timestamp).toLocaleString();
            
            let ocrHtml = '';
            if (log.ocr_text) {
                ocrHtml = `<div class="log-ocr">${escapeHtml(log.ocr_text)}</div>`;
            }

            card.innerHTML = `
                <div class="log-header">
                    <span>#${log.id}</span>
                    <span>${time}</span>
                </div>
                <div class="log-title">${escapeHtml(log.title || 'Unknown Title')}</div>
                <div><span class="log-process">${escapeHtml(log.process_name || 'Unknown')}</span></div>
                ${ocrHtml}
                <button class="log-img-btn" data-filename="${log.image_filename}">View Screenshot</button>
            `;
            
            // Add event listener for image button
            const imgBtn = card.querySelector('.log-img-btn');
            imgBtn.addEventListener('click', () => {
                if(log.image_filename) {
                    openModal(`/api/image/${log.image_filename}`, log.title);
                } else {
                    alert("No screenshot available for this log.");
                }
            });

            logGrid.appendChild(card);
        });
    }

    // Modal logic
    function openModal(imgSrc, title) {
        modal.style.display = "block";
        modalImg.src = imgSrc;
        captionText.innerHTML = escapeHtml(title);
    }

    closeModalBtn.onclick = function() {
        modal.style.display = "none";
        modalImg.src = "";
    }

    window.onclick = function(event) {
        if (event.target == modal) {
            modal.style.display = "none";
            modalImg.src = "";
        }
    }

    // Utility: escape HTML to prevent XSS
    function escapeHtml(unsafe) {
        return unsafe
             .replace(/&/g, "&amp;")
             .replace(/</g, "&lt;")
             .replace(/>/g, "&gt;")
             .replace(/"/g, "&quot;")
             .replace(/'/g, "&#039;");
    }

    // Initial fetch
    fetchLogs();

    // Refresh button
    refreshBtn.addEventListener('click', fetchLogs);

    // Auto refresh every 30 seconds
    setInterval(fetchLogs, 30000);
});
