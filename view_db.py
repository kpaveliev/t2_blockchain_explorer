import lmdb
import json
import os
from typing import List, Dict, Tuple

# --- Конфигурация ---
# Убедимся, что путь корректен относительно места запуска скрипта
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LMDB_PATH = os.path.join(SCRIPT_DIR, "bitcoin_address_index")
MAX_RECORDS_TO_DISPLAY = 20

def print_separator(title: str):
    """Выводит заголовок раздела с разделителями."""
    print("\n" + "=" * 80)
    print(f"| {title.center(76)} |")
    print("=" * 80)

def get_db_stats():
    """
    Получает статистику и последние записи из обеих LMDB под-баз.
    """
    try:
        # Открываем LMDB в режиме "только для чтения" (readonly=True),
        # чтобы не мешать основному процессу индексации.
        env = lmdb.open(LMDB_PATH, max_dbs=3, readonly=True, create=False)
        # Открываем под-базы данных
        address_db = env.open_db(b'address_transactions')
        utxo_db = env.open_db(b'utxo_outputs') 
        meta_db = env.open_db(b'meta_info')
    except Exception as e:
        print(f"❌ Ошибка открытия LMDB. Убедитесь, что база существует по пути ({LMDB_PATH}). Ошибка: {e}")
        return

    # 1. Чтение метаданных
    print_separator("СТАТУС ИНДЕКСАТОРА")
    last_indexed_height = -1
    with env.begin(db=meta_db) as txn:
        height_bytes = txn.get(b'last_indexed_block')
        if height_bytes:
            # Запрашиваем информацию о последней проиндексированной высоте
            last_indexed_height = int(height_bytes.decode('utf-8'))

    print(f"✅ LMDB открыта успешно.")
    print(f"Последняя проиндексированная высота: {last_indexed_height}")
    print("-" * 50)


    # 2. Чтение последних записей из UTXO DB
    print_separator(f"UTXO OUTPUTS (ПОСЛЕДНИЕ {MAX_RECORDS_TO_DISPLAY} ЗАПИСЕЙ)")
    
    utxo_list: List[Tuple[str, str]] = []
    total_utxo_count = 0
    
    with env.begin(db=utxo_db) as txn:
        # Используем stat() для получения общего количества записей
        total_utxo_count = txn.stat()['entries']
        
        cursor = txn.cursor()
        
        # Переходим к концу (last=True) и двигаемся назад (prev())
        if cursor.last():
            key, value = cursor.item()
            
            for i in range(MAX_RECORDS_TO_DISPLAY):
                if not key:
                    break
                    
                try:
                    # Ключ: txid:vout
                    utxo_key = key.decode('utf-8')
                    # Значение: адрес (просто строка, не JSON)
                    utxo_address = value.decode('utf-8')
                    utxo_list.append((utxo_key, utxo_address))
                except Exception as e:
                    print(f"ВНИМАНИЕ: Ошибка декодирования UTXO: {e}")
                    
                # Переходим к предыдущей записи
                if not cursor.prev():
                    break
                key, value = cursor.item()

    print(f"Всего UTXO в базе: {total_utxo_count}")
    print("-" * 50)
    print(f"{'КЛЮЧ (TXID:VOUT)':<40} | {'ADDRESS'}")
    print("-" * 80)
    
    # Выводим собранные UTXO в обратном порядке (от самых последних проиндексированных)
    for key, address in reversed(utxo_list):
        print(f"{key[:38]+'...':<40} | {address}")
        
    if not utxo_list and total_utxo_count > 0:
        print("База UTXO содержит записи, но не удалось их прочитать (возможно, ошибка кодирования).")
    elif total_utxo_count == 0:
        print("База UTXO пуста или не содержит записей.")


    # 3. Чтение последних записей из ADDRESS-TXID DB
    print_separator(f"ADDRESS-TXID INDEX (ПОСЛЕДНИЕ {MAX_RECORDS_TO_DISPLAY} ЗАПИСЕЙ)")
    
    address_list: List[Tuple[str, List[str]]] = []
    total_address_count = 0
    
    with env.begin(db=address_db) as txn:
        # Используем stat() для получения общего количества записей
        total_address_count = txn.stat()['entries']
        
        cursor = txn.cursor()
        
        # Переходим к концу (last=True) и двигаемся назад (prev())
        if cursor.last():
            key, value = cursor.item()
            
            for i in range(MAX_RECORDS_TO_DISPLAY):
                if not key:
                    break
                
                try:
                    # Ключ: Address
                    address = key.decode('utf-8')
                    # Значение: JSON-список TXID
                    txids = json.loads(value.decode('utf-8'))
                    address_list.append((address, txids))
                except Exception as e:
                    print(f"ВНИМАНИЕ: Ошибка декодирования Address-TXID: {e}")
                    
                # Переходим к предыдущей записи
                if not cursor.prev():
                    break
                key, value = cursor.item()
        
    print(f"Всего уникальных адресов в базе: {total_address_count}")
    print("-" * 50)
    print(f"{'АДРЕС':<38} | {'КОЛ-ВО TX':<10} | {'ПОСЛЕДНИЙ TXID'}")
    print("-" * 80)
    
    # Выводим собранные адреса в обратном порядке
    for address, txids in reversed(address_list):
        tx_count = len(txids)
        # Последний TXID в списке - это последний по времени, связанный с этим адресом
        last_txid = txids[-1] if txids else 'N/A' 
        print(f"{address:<38} | {tx_count:<10} | {last_txid[:20]}...")

    if not address_list and total_address_count > 0:
        print("База ADDRESS-TXID содержит записи, но не удалось их прочитать (возможно, ошибка кодирования).")
    elif total_address_count == 0:
        print("База ADDRESS-TXID пуста или не содержит записей.")


    env.close()

if __name__ == '__main__':
    get_db_stats()