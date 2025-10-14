# Bitcoin Address Indexer (v.1.2)

Локальный высокопроизводительный индексатор блокчейна Bitcoin, использующий LMDB и RPC-интерфейс Bitcoin Core для построения индекса транзакций по адресам. Поддерживает все современные типы адресов: Legacy (P2PKH), SegWit (P2WPKH) и Taproot (P2TR).

## 🚀 Настройка окружения

### 1.1. Создание виртуального окружения
```bash
# Создаем окружение
python3 -m venv venv

# Активируем
# Linux/macOS
source venv/bin/activate
# Windows
.\venv\Scripts\activate

## Установка зависимостей
```bash
pip install -r requirements.txt

## Конфигурация .env
Скопируйте .env.example в .env и настройте параметры:

BITCOIN_RPC_USER=your_username
BITCOIN_RPC_PASSWORD=your_password
BITCOIN_RPC_PORT=8332        # 8332 (Mainnet) или 18332 (Testnet)
BITCOIN_NETWORK=main         # main, test или regtest

## Запуск индексатора
```bash
python BitcoinIndexer.py

## Логирование
- INFO: Статус обработки блоков и базы данных
- DEBUG: Детальная информация о UTXO и адресах

