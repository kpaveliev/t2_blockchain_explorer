import json
import lmdb
from flask import Flask, render_template, request, jsonify
import os

app = Flask(__name__)

# Конфигурация LMDB
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LMDB_PATH = os.path.join(SCRIPT_DIR, "bitcoin_address_index")

# Инициализация LMDB
env = lmdb.open(LMDB_PATH, max_dbs=3, create=False)
address_db = env.open_db(b'address_transactions')
utxo_db = env.open_db(b'utxo_outputs')
meta_db = env.open_db(b'meta_info')

def find_address_in_database(address):
    """Ищет адрес в базе данных, игнорируя регистр"""
    try:
        with env.begin(db=address_db) as txn:
            cursor = txn.cursor()
            
            # Вариант 1: Точное совпадение
            exact_match = txn.get(address.encode('utf-8'))
            if exact_match:
                return address, json.loads(exact_match.decode('utf-8'))
            
            # Вариант 2: Поиск без учета регистра
            address_lower = address.lower()
            for key, value in cursor:
                try:
                    key_str = key.decode('utf-8')
                    if key_str.lower() == address_lower:
                        return key_str, json.loads(value.decode('utf-8'))
                except Exception as e:
                    continue
            
            return None, None
    
    except Exception as e:
        print(f"Error searching for address {address}: {e}")
        return None, None

def get_transaction_history(address):
    """Получает историю транзакций для адреса (с поиском без учета регистра)"""
    actual_address, history = find_address_in_database(address)
    if history:
        return history
    return []

def get_utxo_for_address(address):
    """Находит все UTXO для адреса (с поиском без учета регистра)"""
    utxos = []
    try:
        # Сначала находим правильный регистр адреса
        actual_address, _ = find_address_in_database(address)
        if not actual_address:
            return utxos
            
        with env.begin(db=utxo_db) as txn:
            cursor = txn.cursor()
            for key, value in cursor:
                try:
                    if value.decode('utf-8') == actual_address:
                        utxos.append(key.decode('utf-8'))
                except Exception as e:
                    continue
        return utxos
    except Exception as e:
        print(f"Error getting UTXO for {address}: {e}")
        return utxos

def get_last_indexed_height():
    """Получает последнюю проиндексированную высоту"""
    try:
        with env.begin(db=meta_db) as txn:
            height_bytes = txn.get(b'last_indexed_height')
            if height_bytes:
                return int(height_bytes.decode('utf-8'))
        return 0
    except Exception as e:
        print(f"Error getting last indexed height: {e}")
        return 0

@app.route('/')
def index():
    """Главная страница"""
    last_height = get_last_indexed_height()
    return render_template('index.html', last_height=last_height)

@app.route('/search')
def search():
    """Поиск транзакции или адреса"""
    query = request.args.get('q', '').strip()
    
    if not query:
        return render_template('index.html', error="Введите запрос для поиска")
    
    # Определяем тип запроса по формату
    if len(query) == 64:  # TXID (64 символа)
        return transaction_detail(query)
    elif 25 <= len(query) <= 62:  # Адрес Bitcoin (разные длины)
        return address_detail(query)
    else:
        return render_template('index.html', error="Неверный формат запроса. Введите TXID (64 символа) или Bitcoin адрес")

@app.route('/transaction/<txid>')
def transaction_detail(txid):
    """Детальная страница транзакции"""
    try:
        # Получаем историю транзакции через адреса
        related_addresses = []
        
        # Ищем адреса, связанные с этой транзакцией
        with env.begin(db=address_db) as txn:
            cursor = txn.cursor()
            for key, value in cursor:
                try:
                    tx_list = json.loads(value.decode('utf-8'))
                    if txid in tx_list:
                        related_addresses.append(key.decode('utf-8'))
                except Exception as e:
                    continue
        
        # Ищем UTXO этой транзакции
        transaction_utxos = []
        with env.begin(db=utxo_db) as txn:
            cursor = txn.cursor()
            for key, value in cursor:
                try:
                    key_str = key.decode('utf-8')
                    if key_str.startswith(txid + ':'):
                        transaction_utxos.append({
                            'utxo': key_str,
                            'address': value.decode('utf-8')
                        })
                except Exception as e:
                    continue
        
        return render_template('transaction.html', 
                             txid=txid,
                             addresses=related_addresses,
                             utxos=transaction_utxos)
    
    except Exception as e:
        print(f"Error in transaction_detail: {e}")
        return render_template('index.html', error=f"Ошибка при обработке транзакции: {e}")

@app.route('/address/<address>')
def address_detail(address):
    """Детальная страница адреса"""
    try:
        # Находим фактический адрес в базе (с правильным регистром)
        actual_address, history_data = find_address_in_database(address)
        
        if not actual_address:
            return render_template('index.html', error=f"Адрес {address} не найден в базе данных")
        
        # История транзакций
        history = history_data if history_data else []
        
        # Текущие UTXO
        utxos = get_utxo_for_address(actual_address)
        
        # Статистика
        stats = {
            'total_transactions': len(history),
            'total_utxos': len(utxos),
            'first_seen': history[0] if history else None,
            'last_seen': history[-1] if history else None
        }
        
        return render_template('address.html',
                             address=actual_address,  # Используем найденный адрес
                             history=history,
                             utxos=utxos,
                             stats=stats)
    
    except Exception as e:
        print(f"Error in address_detail: {e}")
        return render_template('index.html', error=f"Ошибка при обработке адреса: {e}")

@app.route('/api/transaction/<txid>')
def api_transaction(txid):
    """API для получения информации о транзакции"""
    try:
        related_addresses = []
        
        with env.begin(db=address_db) as txn:
            cursor = txn.cursor()
            for key, value in cursor:
                try:
                    tx_list = json.loads(value.decode('utf-8'))
                    if txid in tx_list:
                        related_addresses.append(key.decode('utf-8'))
                except Exception as e:
                    continue
        
        return jsonify({
            'txid': txid,
            'addresses': related_addresses
        })
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/address/<address>')
def api_address(address):
    """API для получения информации об адресе"""
    try:
        actual_address, history_data = find_address_in_database(address)
        
        if not actual_address:
            return jsonify({'error': 'Address not found'}), 404
        
        utxos = get_utxo_for_address(actual_address)
        
        return jsonify({
            'address': actual_address,
            'transaction_count': len(history_data) if history_data else 0,
            'utxo_count': len(utxos),
            'transactions': history_data if history_data else [],
            'utxos': utxos
        })
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)