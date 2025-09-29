import sys
import os
import logging
import time
import lmdb
import json
import functools
from bitcoinrpc.authproxy import AuthServiceProxy, JSONRPCException

# Настройка логирования
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Конфигурация Bitcoin Core RPC
BITCOIN_RPC_USER = "-"
BITCOIN_RPC_PASSWORD = "-"
BITCOIN_RPC_HOST = "-"
BITCOIN_RPC_PORT = 0

# --- Путь к LMDB ---
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LMDB_PATH = os.path.join(SCRIPT_DIR, "bitcoin_address_index")
LMDB_MAP_SIZE = 10 * 1024 * 1024 * 1024  # 10 ГБ

# Инициализация LMDB
try:
    env = lmdb.open(LMDB_PATH, map_size=LMDB_MAP_SIZE, max_dbs=2, create=True)
    address_db = env.open_db(b'address_transactions')
    meta_db = env.open_db(b'meta_info')
except Exception as e:
    logging.error(f"Ошибка инициализации LMDB: {e}")
    sys.exit(1)


# LRU кэш для RPC-запросов
@functools.lru_cache(maxsize=5000)
def get_transaction_from_rpc(rpc, txid):
    """
    Получает полные данные транзакции по txid, используя кэш.
    """
    try:
        # Эта строка будет выполняться только при кэш-промахе
        return rpc.getrawtransaction(txid, 1)
    except JSONRPCException as e:
        logging.error(f"Ошибка RPC при получении транзакции {txid}: {e}")
        return None

def connect_to_rpc():
    """Устанавливает соединение с Bitcoin Core RPC."""
    rpc_connection = AuthServiceProxy(
        f"http://{BITCOIN_RPC_USER}:{BITCOIN_RPC_PASSWORD}@{BITCOIN_RPC_HOST}:{BITCOIN_RPC_PORT}"
    )
    try:
        rpc_connection.getblockchaininfo()
        logging.info("Успешно подключено к Bitcoin Core RPC.")
        return rpc_connection
    except JSONRPCException as e:
        logging.error(f"Ошибка подключения к RPC: {e}")
        sys.exit(1)
    except Exception as e:
        logging.error(f"Непредвиденная ошибка подключения: {e}")
        sys.exit(1)

def get_last_indexed_block():
    """Получает высоту последнего проиндексированного блока из LMDB."""
    with env.begin(db=meta_db) as txn:
        data = txn.get(b'last_indexed_block_height')
        if data:
            return int(data.decode('utf-8'))
        return -1 # Начинаем с 0, если индекс пуст

def update_last_indexed_block(height):
    """Обновляет высоту последнего проиндексированного блока в LMDB."""
    with env.begin(db=meta_db, write=True) as txn:
        txn.put(b'last_indexed_block_height', str(height).encode('utf-8'))

# Изменено: Добавлен параметр total_blockchain_height для логирования прогресса
def index_block(rpc, block_height, total_blockchain_height):
    """
    Основная логика индексатора.
    Проходит по транзакциям блока, извлекает адреса и обновляет индекс.
    """
    try:
        # 1. Получение хеша блока и логирование полного хеша
        block_hash = rpc.getblockhash(block_height)
        
        # Обновленный лог: Текущая высота / Общая высота + Полный хеш
        logging.info(f"--- ИНДЕКСАЦИЯ: {block_height}/{total_blockchain_height} --- Полный хеш: {block_hash}") 
        
        # 2. Получение полного блока с декодированными транзакциями
        block = rpc.getblock(block_hash, 2)
        
        # 3. Логгирование базовой информации о Блоке
        num_tx = len(block.get('tx', []))
        block_size = block.get('size', 'N/A')
        block_time = block.get('time', 'N/A')
        
        # Обновленный лог: Базовая информация о блоке, убрано слово "БЛОК"
        logging.info(f"--- ДАННЫЕ ВЫСОТЫ {block_height} --- Транзакций: {num_tx}, Размер: {block_size} байт, Время (UNIX): {block_time}")
        
        # Обрабатываем каждую транзакцию в блоке
        with env.begin(db=address_db, write=True) as txn:
            for tx in block['tx']:
                txid = tx['txid']
                
                # Обработка выходов (получателей)
                for vout in tx['vout']:
                    try:
                        addresses = vout['scriptPubKey']['addresses']
                        for address in addresses:
                            update_address_index(txn, address, txid)
                    except KeyError:
                        continue # Пропускаем выходы без адресов (например, OP_RETURN)
                
                # Обработка входов (отправителей)
                for vin in tx['vin']:
                    # Пропускаем 'coinbase' транзакции (первая транзакция в блоке)
                    if 'coinbase' in vin:
                        continue
                    
                    prev_txid = vin['txid']
                    # Используем нашу кэшируемую функцию для получения данных
                    prev_tx = get_transaction_from_rpc(rpc, prev_txid)
                    
                    if not prev_tx:
                        logging.warning(f"Пропущена транзакция {txid} из-за ошибки в RPC-запросе для prev_txid: {prev_txid}")
                        continue
                    
                    try:
                        # Извлекаем адрес из соответствующего vout предыдущей транзакции
                        # n - это индекс vout в предыдущей транзакции
                        prev_vout = prev_tx['vout'][vin['vout']]
                        addresses = prev_vout['scriptPubKey']['addresses']
                        for address in addresses:
                            update_address_index(txn, address, txid)
                    except (KeyError, IndexError):
                        logging.warning(f"Не удалось найти адрес для входа в txid: {txid}")
                        continue
        
        # Финальный лог: подтверждение завершения индексации
        logging.info(f"Высота {block_height} успешно проиндексирована.")
        update_last_indexed_block(block_height)
        return True
    
    except JSONRPCException as e:
        if "Block height out of range" in str(e):
            logging.info(f"Достигнут конец блокчейна. Ждём новый блок...")
            return False
        else:
            logging.error(f"Произошла ошибка RPC: {e}")
            return False
    except Exception as e:
        logging.error(f"Произошла непредвиденная ошибка: {e}")
        return False
        
def update_address_index(txn, address, txid):
    """
    Добавляет txid к списку транзакций для данного адреса в LMDB.
    Используем JSON для хранения списка, так как LMDB работает с байтами.
    """
    address_bytes = address.encode('utf-8')
    
    existing_data = txn.get(address_bytes)
    if existing_data:
        # Если данные уже есть, десериализуем список
        txids_list = json.loads(existing_data.decode('utf-8'))
        # Если txid уже в списке, ничего не делаем (избегаем дубликатов)
        if txid not in txids_list:
            txids_list.append(txid)
            # Внимание: LMDB требует байты, поэтому сериализуем и кодируем
            txn.put(address_bytes, json.dumps(txids_list).encode('utf-8'))
    else:
        # Если адреса нет, создаем новую запись со списком
        txn.put(address_bytes, json.dumps([txid]).encode('utf-8'))


def main():
    """Основная функция, запускающая процесс индексации."""
    rpc = connect_to_rpc()
    
    # Получаем высоту последнего проиндексированного блока
    last_indexed_height = get_last_indexed_block()
    logging.info(f"Возобновление индексации с высоты {last_indexed_height + 1}")
    
    while True:
        try:
            current_blockchain_height = rpc.getblockcount()
            
            if last_indexed_height < current_blockchain_height:
                block_to_index = last_indexed_height + 1
                # Изменено: Передаем общую высоту блокчейна в index_block
                success = index_block(rpc, block_to_index, current_blockchain_height)
                if success:
                    last_indexed_height = block_to_index
                else:
                    # Если произошла ошибка, ждем и пробуем снова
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
            time.sleep(60)

if __name__ == "__main__":
    main()
