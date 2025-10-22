import sys
import os
import logging
import json
import functools
import time 
import decimal 
from dotenv import load_dotenv

# Внешние библиотеки
from bitcoinrpc.authproxy import AuthServiceProxy, JSONRPCException

# --- КОНФИГУРАЦИЯ И ЗАВИСИМОСТИ ---

# Настройка логирования: Устанавливаем уровень ERROR для чистого вывода.
logging.basicConfig(level=logging.ERROR, format='%(asctime)s - %(levelname)s - %(message)s') 

# !!! ВАЖНО: ОТСУТСТВИЕ ЗАВИСИМОСТИ !!!
# Программа полностью полагается на RPC. Внешний декодер не используется.

# Загружаем переменные окружения
load_dotenv() 

# Конфигурация RPC
BITCOIN_RPC_USER = os.getenv('BITCOIN_RPC_USER', 'user')
BITCOIN_RPC_PASSWORD = os.getenv('BITCOIN_RPC_PASSWORD', 'password')
BITCOIN_RPC_HOST = os.getenv('BITCOIN_RPC_HOST', '127.0.0.1')
try:
    BITCOIN_RPC_PORT = int(os.getenv('BITCOIN_RPC_PORT', 8332)) 
except ValueError:
    logging.error("Ошибка: BITCOIN_RPC_PORT должен быть целым числом.")
    sys.exit(1)

# --- Настройка RPC-соединения ---
@functools.lru_cache(maxsize=1)
def connect_to_rpc():
    """Устанавливает и возвращает RPC-соединение."""
    url = f"http://{BITCOIN_RPC_USER}:{BITCOIN_RPC_PASSWORD}@{BITCOIN_RPC_HOST}:{BITCOIN_RPC_PORT}"
    try:
        rpc = AuthServiceProxy(url, timeout=60)
        # Проверяем соединение
        rpc.getblockchaininfo() 
        print("✅ RPC-соединение установлено успешно.")
        return rpc
    except Exception as e:
        print(f"❌ Ошибка подключения RPC: {e}")
        print("   Проверьте, запущен ли узел Bitcoin Core и совпадают ли настройки в .env.")
        sys.exit(1)

# --- Вспомогательные функции ---

def get_txid_from_block(rpc, block_height: int) -> str | None:
    """Получает первую не-Coinbase TXID из указанного блока."""
    try:
        block_hash = rpc.getblockhash(block_height)
        # Уровень детализации 2 дает полный JSON с транзакциями внутри блока
        block_data = rpc.getblock(block_hash, 2) 
        
        # Находим первую транзакцию, которая НЕ является Coinbase
        for tx in block_data['tx']:
            if not 'coinbase' in tx['vin'][0]:
                return tx['txid']
        
        return None 
    except JSONRPCException as e:
        # Для очень старых блоков может быть ошибка, если узел не настроен с -txindex=1
        print(f"   ⚠️ Ошибка RPC при получении блока #{block_height}: {e.error.get('message', 'Неизвестная ошибка')}")
        return None
    except Exception as e:
        print(f"   ❌ Непредвиденная ошибка при поиске TXID: {e}")
        return None

def check_transaction_decoding(rpc, txid: str, test_name: str, block_height: int):
    """
    Тестирует декодирование адреса отправителя с выводом полного RPC-ответа для UTXO.
    """
    print(f"\n=========================================================")
    print(f"--- {test_name} (Блок #{block_height}) ---")
    print(f"TXID: {txid}")
    print(f"=========================================================")
    
    try:
        # Получаем текущую транзакцию
        transaction_data = rpc.getrawtransaction(txid, 1)
        
        # Берем только первый вход (VIN) для простоты анализа
        if not transaction_data['vin'] or 'coinbase' in transaction_data['vin'][0]:
            print("   -> (COINBASE) Первая транзакция блока. Нет отправителя для анализа.")
            return

        vin_entry = transaction_data['vin'][0]
        prev_txid = vin_entry['txid']
        vout_index = vin_entry['vout']
        
        print(f"Анализ Входа (vin[0]): Prev TXID {prev_txid[:18]}... VOUT {vout_index}")
        
        try:
            # Получаем транзакцию, откуда берутся деньги (UTXO)
            utxo_transaction = rpc.getrawtransaction(prev_txid, 1)

            # Извлекаем данные ВЫХОДА (vout) ИЗ ПРЕДЫДУЩЕЙ транзакции
            utxo_output = utxo_transaction['vout'][vout_index]
            script_pub_key = utxo_output.get('scriptPubKey', {})
            
            # --- ВЫВОД ПОЛНОГО RPC ОТВЕТА (как запрошено) ---
            print("\n================================================================================")
            print(f"--- ПОЛНЫЙ RPC ОТВЕТ ДЛЯ ПРЕДЫДУЩЕЙ ТРАНЗАКЦИИ (UTXO) ---")
            print(f"--- TXID: {prev_txid} ---")
            print("================================================================================")
            # Печатаем полный JSON ответ UTXO
            print(json.dumps(utxo_transaction, indent=4, default=str)) 
            print("================================================================================")
            
            # --- АНАЛИЗ ---
            
            # Проверка на наличие 'address' (singular) или 'addresses' (plural)
            has_address_plural = 'addresses' in script_pub_key and isinstance(script_pub_key['addresses'], list) and len(script_pub_key['addresses']) > 0
            has_address_singular = 'address' in script_pub_key and isinstance(script_pub_key['address'], str)
            
            print("--------------------------------------------------------------------------------")
            if has_address_plural or has_address_singular:
                # Извлекаем адрес
                sender_address = script_pub_key.get('address')
                if not sender_address and has_address_plural:
                    sender_address = script_pub_key['addresses'][0]
                    
                print(f"✅ АНАЛИЗ: Поле 'address' или 'addresses' НАЙДЕНО в RPC-ответе.")
                print(f"   Адрес (из RPC): {sender_address}")
            else:
                script_type = script_pub_key.get('type', 'Unknown')
                print(f"❌ АНАЛИЗ: Поле 'address' или 'addresses' ОТСУТСТВУЕТ в RPC-ответе.")
                print(f"   Тип скрипта: {script_type}. Для декодирования этого типа нужен внешний декодер.")
                
        except JSONRPCException as e:
            print(f"❌ Ошибка RPC при запросе UTXO {prev_txid}:{vout_index}: {e.error.get('message', 'Неизвестная ошибка')}")
        except Exception as e:
            print(f"❌ Непредвиденная ошибка при обработке VIN: {e}")

    except JSONRPCException as e:
        print(f"❌ Ошибка RPC при запросе TXID {txid[:10]}...: {e.error.get('message', 'Неизвестная ошибка')}")
    except Exception as e:
        print(f"❌ Непредвиденная ошибка: {e}")

# --- Основная логика ---

if __name__ == '__main__':
    rpc = connect_to_rpc()
    
    TXID_OLD = None
    TXID_NEW = None
    
    try:
        current_height = rpc.getblockcount()

        # 1. Старая транзакция (повышаем вероятность P2PK или старого P2PKH)
        # Блок #85000 достаточно старый, чтобы показать P2PK или P2PKH без поля addresses 
        # (зависит от версии узла, но для P2PK field addresses всегда отсутствует)
        OLD_HEIGHT = 80000 
        if current_height >= OLD_HEIGHT:
            TXID_OLD = get_txid_from_block(rpc, OLD_HEIGHT)
        
        # 2. Новая транзакция (Современная, SegWit/P2SH, где адрес должен быть)
        NEW_HEIGHT = current_height - 1 
        if NEW_HEIGHT < 1: NEW_HEIGHT = 1
        TXID_NEW = get_txid_from_block(rpc, NEW_HEIGHT)
             
    except Exception as e:
         print(f"❌ Не удалось автоматически найти TXID: {e}. Проверьте синхронизацию узла.")
         sys.exit(1)


    print("\n\n################################################################")
    print("### СТАРТ ТЕСТИРОВАНИЯ ДЕКОДИРОВАНИЯ АДРЕСОВ (ТОЛЬКО RPC, ПОЛНЫЙ JSON) ###")
    print("################################################################")
    
    # ТЕСТ 1: Старая транзакция (Показывает, что поле 'address' может отсутствовать)
    if TXID_OLD:
         check_transaction_decoding(rpc, TXID_OLD, f"ТЕСТ 1: СТАРАЯ ТРАНЗАКЦИЯ", OLD_HEIGHT) 
    else:
         print(f"\nПропущено: Не удалось найти TXID для теста в блоке #{OLD_HEIGHT}. Узел не синхронизирован до этой высоты.")
         
    # ТЕСТ 2: Новая транзакция (Показывает, что поле 'address' присутствует)
    if TXID_NEW:
         check_transaction_decoding(rpc, TXID_NEW, f"ТЕСТ 2: СОВРЕМЕННАЯ ТРАНЗАКЦИЯ", NEW_HEIGHT)
    else:
         print(f"\nПропущено: Не удалось найти TXID для теста в блоке #{NEW_HEIGHT}.")

    print("\n\n########################################################")
    print("### ТЕСТИРОВАНИЕ ЗАВЕРШЕНО ###")
