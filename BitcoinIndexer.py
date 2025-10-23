import sys
import os
import logging
import time
import lmdb
import json
import functools
from dotenv import load_dotenv

from bitcoinrpc.authproxy import AuthServiceProxy, JSONRPCException

# Импортируем наш декодер
try:
    from address_decoder import decode_script_to_address
except ImportError:
    print("❌ Ошибка: Не найден файл 'address_decoder.py'. Убедитесь, что он сохранен в папке проекта.")
    sys.exit(1)

# Настройка логирования
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')

# Загружаем переменные окружения из файла .env
load_dotenv()

# Конфигурация Bitcoin Core RPC
BITCOIN_RPC_USER = os.getenv('BITCOIN_RPC_USER', 'user')
BITCOIN_RPC_PASSWORD = os.getenv('BITCOIN_RPC_PASSWORD', 'password')
BITCOIN_RPC_HOST = os.getenv('BITCOIN_RPC_HOST', '127.0.0.1')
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
    address_db = env.open_db(b'address_transactions')
    utxo_db = env.open_db(b'utxo_outputs')
    meta_db = env.open_db(b'meta_info')
    logging.info("LMDB инициализирована успешно.")
except Exception as e:
    logging.error(f"Ошибка инициализации LMDB: {e}")
    sys.exit(1)

# LRU кэш для RPC-запросов
@functools.lru_cache(maxsize=128)
def rpc_getblockhash(rpc, height):
    return rpc.getblockhash(height)

@functools.lru_cache(maxsize=128)
def rpc_getblock(rpc, block_hash, verbosity):
    return rpc.getblock(block_hash, verbosity)

# --- Вспомогательные функции для LMDB ---

def set_last_indexed_height(height):
    """Обновляет высоту последнего проиндексированного блока."""
    with env.begin(write=True) as txn:
        logging.debug(f"[LMDB:meta_info] ЗАПИСЬ: last_indexed_height = {height}")
        txn.put(b'last_indexed_height', str(height).encode('utf-8'), db=meta_db)

def get_last_indexed_height():
    """Получает высоту последнего проиндексированного блока."""
    with env.begin() as txn:
        height_bytes = txn.get(b'last_indexed_height', db=meta_db)
        if height_bytes:
            height = int(height_bytes.decode('utf-8'))
            logging.debug(f"[LMDB:meta_info] ЧТЕНИЕ: last_indexed_height = {height}")
            return height
        logging.debug("[LMDB:meta_info] База meta_db пуста, начинаем с блока 0")
        return -1

def add_txid_to_address_history(address, txid, role="адрес"):
    """Добавляет TXID к истории транзакций адреса."""
    address_key = address.encode('utf-8')
    with env.begin(db=address_db, write=True) as txn:
        logging.debug(f"[LMDB:address_transactions] Проверка истории для адреса: {address}")
        data = txn.get(address_key)
        txid_list = json.loads(data.decode('utf-8')) if data else []
        if txid not in txid_list:
            txid_list.append(txid)
            txn.put(address_key, json.dumps(txid_list).encode('utf-8'))
            logging.debug(f"[LMDB:address_transactions] ЗАПИСЬ: TXID {txid} в историю адреса {address} ({role})")
        else:
            logging.debug(f"[LMDB:address_transactions] TXID {txid} уже существует в истории адреса {address}")

def get_sender_address_from_utxo(utxo_key):
    """
    Ищет адрес отправителя по ключу UTXO и удаляет UTXO из базы.
    """
    utxo_key_bytes = utxo_key.encode('utf-8')
    with env.begin(db=utxo_db, write=True) as txn:
        logging.debug(f"[LMDB:utxo_outputs] Поиск UTXO: {utxo_key}")
        address_bytes = txn.get(utxo_key_bytes)
        if address_bytes:
            txn.delete(utxo_key_bytes)
            address = address_bytes.decode('utf-8')
            logging.debug(f"[LMDB:utxo_outputs] УДАЛЕНИЕ: UTXO {utxo_key} (адрес: {address})")
            return address
        logging.warning(f"[LMDB:utxo_outputs] UTXO {utxo_key} не найден в базе")
        return None

def add_utxo(utxo_key, address):
    """Добавляет новый UTXO в базу данных."""
    with env.begin(db=utxo_db, write=True) as txn:
        logging.debug(f"[LMDB:utxo_outputs] ЗАПИСЬ: UTXO {utxo_key} -> адрес {address}")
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
        rpc.getblockchaininfo()
        logging.info("Успешно подключено к Bitcoin Core RPC.")
        return rpc
    except JSONRPCException as e:
        logging.error(f"Ошибка RPC-вызова (проверьте логин/пароль или статус Core): {e}")
        sys.exit(1)
    except Exception as e:
        logging.error(f"Непредвиденная ошибка подключения: {e}")
        sys.exit(1)

def extract_address_from_script_pubkey(script_pubkey, txid, vout_index):
    """
    Извлекает адрес из scriptPubKey, используя сначала RPC, затем декодер.
    """
    # Первая попытка: извлечение через RPC
    receiver_address = script_pubkey.get('address')
    if not receiver_address and 'addresses' in script_pubkey:
        addresses = script_pubkey['addresses']
        if addresses:
            receiver_address = addresses[0]
            logging.debug(f"   [VOUT #{vout_index}] ✅ RPC УСПЕХ: Извлечён адрес из 'addresses': {receiver_address}")
            return receiver_address

    if receiver_address:
        logging.debug(f"   [VOUT #{vout_index}] ✅ RPC УСПЕХ: Адрес: {receiver_address}")
        return receiver_address

    # Вторая попытка: использование нашего декодера
    script_hex = script_pubkey.get('hex')
    script_type = script_pubkey.get('type', 'unknown')
    
    if not script_hex:
        logging.debug(f"   [VOUT #{vout_index}] ⚠️ Нет hex-представления скрипта для декодера.")
        return None

    # Пропускаем OP_RETURN и неизвестные типы
    if script_type in ['nulldata', 'unknown']:
        logging.debug(f"   [VOUT #{vout_index}] ❕ ПРОПУСК: Тип скрипта '{script_type}'. Декодирование адреса невозможно.")
        return None

    logging.debug(f"   [VOUT #{vout_index}] ⚠️ RPC НЕ вернул адрес. Тип скрипта: {script_type}. Запуск рукописного декодера.")
    
    try:
        custom_address = decode_script_to_address(script_hex)
        
        if custom_address:
            logging.debug(f"   [VOUT #{vout_index}] 💡 РУКОПИСНЫЙ УСПЕХ: Адрес: {custom_address}")
            return custom_address
        else:
            logging.debug(f"   [VOUT #{vout_index}] ❌ РУКОПИСНЫЙ ПРОВАЛ: Декодер не смог распознать скрипт.")
            return None
            
    except Exception as e:
        logging.error(f"   [VOUT #{vout_index}] ❌ РУКОПИСНЫЙ ПРОВАЛ: Исключение в декодере: {e}")
        return None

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
        logging.debug(f"   [VIN] Coinbase-транзакция, {len(tx['vin'])} вход(ов). Входы пропускаются.")
    else:
        for vin_index, vin in enumerate(tx['vin']):
            prev_txid = vin['txid']
            prev_vout = vin['vout']
            utxo_key = f"{prev_txid}:{prev_vout}"
            logging.debug(f"   [VIN #{vin_index}] Тратится UTXO: {utxo_key}")

            sender_address = get_sender_address_from_utxo(utxo_key)
            if sender_address:
                logging.debug(f"   [VIN #{vin_index}] Восстановлен адрес отправителя: {sender_address}")
                add_txid_to_address_history(sender_address, txid, "отправитель")
            else:
                logging.warning(f"   [VIN #{vin_index}] Не удалось найти UTXO {utxo_key} в базе. Возможно, индекс неполный.")

    # =========================================================================
    # 2.2 Обработка выходов (vout)
    # =========================================================================
    logging.debug(f"   [VOUT] Обработка {len(tx['vout'])} выход(ов) для TXID: {txid}")
    
    successful_outputs = 0
    for vout_index, vout in enumerate(tx['vout']):
        vout_n = vout['n']
        logging.debug(f"   [VOUT #{vout_index}] Обработка выхода: {txid}:{vout_n}")

        if 'scriptPubKey' in vout:
            script_pubkey = vout['scriptPubKey']
            
            # Используем нашу улучшенную функцию извлечения адреса
            receiver_address = extract_address_from_script_pubkey(script_pubkey, txid, vout_index)

            if receiver_address:
                utxo_key = f"{txid}:{vout_n}"
                add_utxo(utxo_key, receiver_address)
                logging.debug(f"   [VOUT #{vout_index}] [LMDB:utxo_outputs] ЗАПИСЬ: Создан новый UTXO {utxo_key} для адреса {receiver_address}")
                add_txid_to_address_history(receiver_address, txid, "получатель")
                successful_outputs += 1
            else:
                logging.debug(f"   [VOUT #{vout_index}] Не удалось извлечь адрес для выхода {txid}:{vout_n}. Пропуск.")
        else:
            logging.debug(f"   [VOUT #{vout_index}] Поле scriptPubKey отсутствует для выхода {txid}:{vout_n}. Пропуск.")

    # Логируем общий результат обработки транзакции
    if successful_outputs > 0:
        logging.info(f"[{current_tx_index}/{total_tx_in_block}] ✅ Транзакция {txid[:10]}... обработана успешно. Извлечено {successful_outputs} адрес(ов).")
    else:
        logging.warning(f"[{current_tx_index}/{total_tx_in_block}] ⚠️ Транзакция {txid[:10]}...: не удалось извлечь ни одного адреса.")

def index_block(rpc, block_height, current_blockchain_height):
    """Индексирует один блок."""
    try:
        logging.info("-" * 80)
        logging.info(f"Начало индексации блока {block_height} из {current_blockchain_height}...")
        
        block_hash = rpc_getblockhash(rpc, block_height)
        logging.debug(f"Получен хеш блока: {block_hash}")
        block = rpc_getblock(rpc, block_hash, 2)
        
        total_tx = len(block['tx'])
        logging.info(f"Блок {block_height} содержит {total_tx} транзакций. Хеш: {block_hash[:10]}...")
        
        successful_txs = 0
        for i, tx in enumerate(block['tx']):
            logging.info(f"   Обработка транзакции {i + 1}/{total_tx}...")
            process_transaction(rpc, tx, i + 1, total_tx)
            successful_txs += 1
            
        set_last_indexed_height(block_height)
        logging.info(f"✅ Блок {block_height} успешно проиндексирован. Обработано {successful_txs}/{total_tx} транзакций.")
        return True
    
    except JSONRPCException as e:
        logging.error(f"❌ Ошибка RPC при получении блока {block_height}: {e}")
        return False
    except Exception as e:
        logging.critical(f"❌ Критическая ошибка при индексации блока {block_height}: {e}")
        return False

def main():
    """Основная функция, запускающая процесс индексации."""
    rpc = connect_to_rpc()
    last_indexed_height = get_last_indexed_height()
    logging.info(f"Возобновление индексации с высоты {last_indexed_height + 1}")
    
    while True:
        try:
            current_blockchain_height = rpc.getblockcount()
            logging.debug(f"Текущая высота блокчейна: {current_blockchain_height}")
            
            if last_indexed_height < current_blockchain_height:
                block_to_index = last_indexed_height + 1
                success = index_block(rpc, block_to_index, current_blockchain_height)
                if success:
                    last_indexed_height = block_to_index
                else:
                    logging.warning(f"Ошибка при индексации блока {block_to_index}. Повтор через 30 секунд.")
                    time.sleep(30)
            else:
                logging.info(f"База данных актуальна. Последняя проиндексированная высота: {last_indexed_height}. Текущая высота блокчейна: {current_blockchain_height}. Ждём новый блок...")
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