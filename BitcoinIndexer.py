import sys
import os
import logging
import time
import lmdb
import json
import functools
from dotenv import load_dotenv

from bitcoinrpc.authproxy import AuthServiceProxy, JSONRPCException

# Убедитесь, что файл address_decoder.py находится в той же директории
try:
    # Пытаемся импортировать реальную функцию декодирования
    from address_decoder import decode_script_to_address
except ImportError:
    # Если импорт не удался, немедленно завершаем работу с ошибкой
    logging.error("Не найден файл 'address_decoder.py'. Убедитесь, что он сохранен в папке проекта. Индексация невозможна без декодера адресов.")
    sys.exit(1)


# Настройка логирования
# Устанавливаем уровень INFO, чтобы видеть ключевые этапы, но оставляем DEBUG для подробностей
# Для активации DEBUG логов измените level=logging.INFO на level=logging.DEBUG
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')

# Загружаем переменные окружения из файла .env
load_dotenv() 

# Конфигурация Bitcoin Core RPC: теперь читается из переменных окружения
BITCOIN_RPC_USER = os.getenv('BITCOIN_RPC_USER', 'user')
BITCOIN_RPC_PASSWORD = os.getenv('BITCOIN_RPC_PASSWORD', 'password')
BITCOIN_RPC_HOST = os.getenv('BITCOIN_RPC_HOST', '127.0.0.1')
# Порт всегда должен быть целым числом
try:
    BITCOIN_RPC_PORT = int(os.getenv('BITCOIN_RPC_PORT', 8332)) 
except ValueError:
    logging.error("Неверное значение BITCOIN_RPC_PORT в .env. Должно быть числом.")
    sys.exit(1)


# --- Путь к LMDB ---
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LMDB_PATH = os.path.join(SCRIPT_DIR, "bitcoin_address_index")
LMDB_MAP_SIZE = 10 * 1024 * 1024 * 1024  # 10 ГБ

# Инициализация LMDB
try:
    env = lmdb.open(LMDB_PATH, map_size=LMDB_MAP_SIZE, max_dbs=3, create=True)
    # 1. База для хранения транзакций по адресу (ADDRESS -> [TXID, ...])
    address_db = env.open_db(b'address_transactions')
    # 2. База для хранения неиспользованных выходов (UTXO KEY -> ADDRESS)
    utxo_db = env.open_db(b'utxo_outputs')
    # 3. База мета-информации
    meta_db = env.open_db(b'meta_info')
    logging.info("LMDB инициализирована успешно.")
except Exception as e:
    logging.error(f"Ошибка инициализации LMDB: {e}")
    sys.exit(1)


# LRU кэш для RPC-запросов
# Кэш хранит результаты RPC-вызовов, чтобы не повторять их
@functools.lru_cache(maxsize=128)
def rpc_getblockhash(rpc, height):
    return rpc.getblockhash(height)

@functools.lru_cache(maxsize=128)
def rpc_getblock(rpc, block_hash, verbosity):
    return rpc.getblock(block_hash, verbosity)

@functools.lru_cache(maxsize=1024)
def rpc_getrawtransaction(rpc, txid):
    return rpc.getrawtransaction(txid, 1)


# --- Вспомогательные функции для LMDB ---

def set_last_indexed_block(height):
    """Обновляет высоту последнего проиндексированного блока."""
    with env.begin(write=True) as txn:
        txn.put(b'last_indexed_block', str(height).encode('utf-8'), db=meta_db)

def get_last_indexed_block():
    """Получает высоту последнего проиндексированного блока."""
    with env.begin() as txn:
        height_bytes = txn.get(b'last_indexed_block', db=meta_db)
        if height_bytes:
            return int(height_bytes.decode('utf-8'))
        return 0

def add_txid_to_address_history(address, txid):
    """Добавляет TXID к истории транзакций адреса."""
    address_key = address.encode('utf-8')
    txid_bytes = txid.encode('utf-8')

    with env.begin(db=address_db, write=True) as txn:
        data = txn.get(address_key)
        
        txid_list = json.loads(data.decode('utf-8')) if data else []
        if txid not in txid_list:
            txid_list.append(txid)
            txn.put(address_key, json.dumps(txid_list).encode('utf-8'))

def get_sender_address_from_utxo(utxo_key):
    """
    Ищет адрес отправителя по ключу UTXO (TXID_создания:VOUT_индекс).
    Одновременно удаляет UTXO из базы (трата).
    """
    utxo_key_bytes = utxo_key.encode('utf-8')

    with env.begin(db=utxo_db, write=True) as txn:
        # 1. Получаем адрес (восстанавливаем отправителя)
        address_bytes = txn.get(utxo_key_bytes)
        
        if address_bytes:
            # 2. Удаляем запись (2.1.5 Удаление из UTXO DB)
            txn.delete(utxo_key_bytes)
            return address_bytes.decode('utf-8')
        return None

def add_utxo(utxo_key, address):
    """Добавляет новый UTXO в базу данных."""
    with env.begin(db=utxo_db, write=True) as txn:
        txn.put(utxo_key.encode('utf-8'), address.encode('utf-8'))

# --- Основные функции логирования и индексации ---

def connect_to_rpc():
    """Устанавливает соединение с Bitcoin Core RPC."""
    rpc_connection_string = (
        f"http://{BITCOIN_RPC_USER}:{BITCOIN_RPC_PASSWORD}@{BITCOIN_RPC_HOST}:{BITCOIN_RPC_PORT}"
    )
    try:
        logging.info(f"Попытка подключения к Bitcoin Core RPC: {BITCOIN_RPC_HOST}:{BITCOIN_RPC_PORT}...")
        rpc = AuthServiceProxy(rpc_connection_string, timeout=30)
        # Проверяем, что соединение установлено
        rpc.getblockchaininfo()
        logging.info("Успешно подключено к Bitcoin Core RPC.")
        return rpc
    except JSONRPCException as e:
        logging.error(f"Ошибка RPC-вызова (проверьте логин/пароль или статус Core): {e}")
        sys.exit(1)
    except Exception as e:
        # Сюда попадают WinError 10061 и 10060
        logging.error(f"Непредвиденная ошибка подключения: {e}")
        sys.exit(1)


def process_transaction(rpc, tx, current_tx_index, total_tx_in_block):
    """
    Обрабатывает одну транзакцию:
    1. Обрабатывает входы (vin): удаляет потраченные UTXO и записывает отправителя.
    2. Обрабатывает выходы (vout): добавляет новые UTXO и записывает получателей.
    """
    txid = tx['txid']
    logging.debug(f"[{current_tx_index}/{total_tx_in_block}] Обработка TXID: {txid}")

    # =========================================================================
    # 2.1 Обработка входов (vin)
    # =========================================================================

    if 'coinbase' in tx['vin'][0]:
        # 2.1.1 Пропускаем Coinbase. У Coinbase нет UTXO для траты.
        logging.debug("   [VIN] Coinbase-транзакция. Входы пропускаются.")
        # Для Coinbase нет отправителя, только награда (выход)
    else:
        # Обработка стандартных входов
        for vin in tx['vin']:
            prev_txid = vin['txid'] # Хеш предыдущей транзакции (TXID_создания)
            prev_vout = vin['vout'] # Индекс выхода (VOUT_индекс)
            
            # 2.1.2 Идентификация UTXO (Сборка Ключа)
            utxo_key = f"{prev_txid}:{prev_vout}"
            logging.debug(f"   [VIN] Тратится UTXO: {utxo_key}")

            # 2.1.3 Поиск адреса отправителя (Запрос к UTXO DB)
            sender_address = get_sender_address_from_utxo(utxo_key)
            
            if sender_address:
                logging.debug(f"   [VIN] Восстановлен адрес отправителя: {sender_address}")
                
                # 2.1.4 Запись в ADDRESS-TXID DB (Отправитель)
                add_txid_to_address_history(sender_address, txid)
                logging.debug(f"   [VIN] Запись {txid} в историю адреса {sender_address} (Отправитель).")
                
                # 2.1.5 Удаление из UTXO DB (Уже произошло внутри get_sender_address_from_utxo)
                logging.debug(f"   [VIN] UTXO {utxo_key} удален из базы данных UTXO.")
            else:
                # Это может произойти, если UTXO был потрачен, но мы пропустили блок/транзакцию
                logging.warning(f"   [VIN] Не удалось найти UTXO {utxo_key} в базе. Возможно, индекс неполный.")


    # =========================================================================
    # 2.2 Обработка выходов (vout)
    # =========================================================================
    for vout in tx['vout']:
        vout_index = vout['n']
        
        if 'scriptPubKey' in vout:
            script_hex = vout['scriptPubKey'].get('hex')
            
            # Попытка декодирования адреса из скрипта
            receiver_address = decode_script_to_address(script_hex)
            
            if receiver_address:
                # 2.2.1 Создание нового UTXO (Новый ключ)
                utxo_key = f"{txid}:{vout_index}"
                
                # 2.2.2 Запись в UTXO DB (Получатель)
                add_utxo(utxo_key, receiver_address)
                logging.debug(f"   [VOUT] Создан новый UTXO: {utxo_key} для адреса {receiver_address}.")
                
                # 2.2.3 Запись в ADDRESS-TXID DB (Получатель)
                add_txid_to_address_history(receiver_address, txid)
                logging.debug(f"   [VOUT] Запись {txid} в историю адреса {receiver_address} (Получатель).")
            else:
                logging.debug(f"   [VOUT] Не удалось декодировать адрес для выхода {txid}:{vout_index}. Пропуск.")


def index_block(rpc, block_height, current_blockchain_height):
    """Индексирует один блок."""
    
    # 1. Получение данных блока
    try:
        logging.info("-" * 80)
        logging.info(f"Начало индексации блока {block_height} из {current_blockchain_height}...")
        
        block_hash = rpc_getblockhash(rpc, block_height)
        # Получаем полную информацию о транзакциях (verbosity=2)
        block = rpc_getblock(rpc, block_hash, 2)
        
        total_tx = len(block['tx'])
        logging.info(f"Блок {block_height} содержит {total_tx} транзакций. Хеш: {block_hash[:10]}...")
        
        # 2. Обработка транзакций (TX)
        for i, tx in enumerate(block['tx']):
            # Логирование начала обработки транзакции
            logging.info(f"   Обработка транзакции {i + 1}/{total_tx}...")
            process_transaction(rpc, tx, i + 1, total_tx)
            
        # 3. Фиксация изменений
        set_last_indexed_block(block_height)
        logging.info(f"Блок {block_height} успешно проиндексирован и зафиксирован.")
        return True
    
    except JSONRPCException as e:
        logging.error(f"Ошибка RPC при получении блока {block_height}: {e}")
        return False
    except Exception as e:
        logging.critical(f"Критическая ошибка при индексации блока {block_height}: {e}")
        return False
        
def main():
    """Основная функция, запускающая процесс индексации."""
    # RPC-соединение
    rpc = connect_to_rpc()
    
    # Получаем высоту последнего проиндексированного блока
    last_indexed_height = get_last_indexed_block()
    logging.info(f"Возобновление индексации с высоты {last_indexed_height + 1}")
    
    while True:
        try:
            # RPC-вызов для получения текущей высоты
            current_blockchain_height = rpc.getblockcount()
            
            if last_indexed_height < current_blockchain_height:
                block_to_index = last_indexed_height + 1
                # Индексируем следующий блок
                success = index_block(rpc, block_to_index, current_blockchain_height)
                if success:
                    last_indexed_height = block_to_index
                else:
                    # Если произошла ошибка, ждем и пробуем снова
                    logging.warning(f"Ошибка при индексации блока {block_to_index}. Повтор через 30 секунд.")
                    time.sleep(30)
            else:
                # Обновленная строка логирования
                logging.info(f"База данных актуальна. "
                             f"Последняя проиндексированная высота: {last_indexed_height}. "
                             f"Текущая высота блокчейна: {current_blockchain_height}. Ждём новый блок...")
                time.sleep(60)
        
        except KeyboardInterrupt:
            logging.info("Индексация прервана пользователем.")
            sys.exit(0)
        except Exception as e:
            logging.error(f"Произошла непредвиденная ошибка в основном цикле: {e}")
            logging.info("Ожидание 60 секунд перед повторной попыткой...")
            time.sleep(60)

if __name__ == "__main__":
    main()