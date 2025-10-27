// Простые улучшения пользовательского опыта
document.addEventListener('DOMContentLoaded', function() {
    // Автофокус на поле поиска
    const searchInput = document.querySelector('input[name="q"]');
    if (searchInput) {
        searchInput.focus();
    }
    
    // Подтверждение длинных запросов
    const searchForms = document.querySelectorAll('form');
    searchForms.forEach(form => {
        form.addEventListener('submit', function(e) {
            const input = this.querySelector('input[name="q"]');
            if (input && input.value.length < 10) {
                alert('Пожалуйста, введите полный TXID (64 символа) или Bitcoin адрес');
                e.preventDefault();
            }
        });
    });
    
    // Копирование TXID/адреса по клику
    const copyElements = document.querySelectorAll('.txid, .address');
    copyElements.forEach(element => {
        element.style.cursor = 'pointer';
        element.title = 'Кликните для копирования';
        
        element.addEventListener('click', function() {
            const text = this.textContent;
            navigator.clipboard.writeText(text).then(() => {
                const originalText = this.textContent;
                this.textContent = 'Скопировано!';
                setTimeout(() => {
                    this.textContent = originalText;
                }, 2000);
            });
        });
    });
});