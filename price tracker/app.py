import sqlite3
import re
import requests
from bs4 import BeautifulSoup
from flask import Flask, render_template, request, jsonify
from apscheduler.schedulers.background import BackgroundScheduler

app = Flask(__name__)
DB_NAME = "database.db"

# USD to INR conversion factor (for global USD store fallback)
USD_TO_INR = 95.90  # Approximate exchange rate

# --- DATABASE SETUP ---
def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            url TEXT UNIQUE NOT NULL,
            target_price REAL NOT NULL,
            current_price REAL,
            image_url TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER,
            price REAL NOT NULL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products (id) ON DELETE CASCADE
        )
    ''')
    conn.commit()
    conn.close()

# --- WEB SCRAPER UTILITY ---
def scrape_product(url):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/119.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9"
    }
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code != 200:
            return None
        
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # 1. Title
        title_tag = soup.find('h1') or soup.find('title')
        title = title_tag.get_text().strip() if title_tag else "Unknown Product"
        if len(title) > 60:
            title = title[:57] + "..."
            
        # 2. Price Extraction (Includes selectors for Indian sites like Amazon.in, Flipkart, etc.)
        price = None
        price_selectors = [
            'span.a-price-whole', '.a-offscreen', '#priceblock_ourprice',
            '._30jeq3', '._16J31d', '.price', '.product-price', '[data-price]', '.pdp-price'
        ]
        
        for selector in price_selectors:
            elem = soup.select_one(selector)
            if elem:
                raw_text = elem.get_text()
                clean_price = re.sub(r'[^\d.]', '', raw_text.replace(',', ''))
                try:
                    price = float(clean_price)
                    break
                except ValueError:
                    continue

        if price is None:
            matches = re.findall(r'[\$₹€]\s?(\d+(?:,\d{3})*(?:\.\d{2})?)', response.text)
            if matches:
                price = float(matches[0].replace(',', ''))

        # If scraped from a global USD page (no ₹ symbol present), auto-convert to INR
        if price and '$' in response.text and '₹' not in response.text:
            price = round(price * USD_TO_INR, 2)

        # 3. Image
        img_tag = soup.find('img', {'id': 'landingImage'}) or soup.find('meta', property='og:image')
        image_url = ""
        if img_tag:
            image_url = img_tag.get('content') or img_tag.get('src') or ""

        return {
            "title": title,
            "price": price if price else 0.0,
            "image_url": image_url
        }
    except Exception as e:
        print(f"Scraping error: {e}")
        return None

# --- BACKGROUND SCHEDULER ---
def update_all_prices():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT id, url FROM products")
    products = cursor.fetchall()

    for pid, url in products:
        scraped = scrape_product(url)
        if scraped and scraped['price'] > 0:
            cursor.execute("UPDATE products SET current_price = ? WHERE id = ?", (scraped['price'], pid))
            cursor.execute("INSERT INTO price_history (product_id, price) VALUES (?, ?)", (pid, scraped['price']))

    conn.commit()
    conn.close()

scheduler = BackgroundScheduler()
scheduler.add_job(func=update_all_prices, trigger="interval", hours=6)
scheduler.start()

# --- ROUTES ---
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/products', methods=['GET'])
def get_products():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("SELECT * FROM products ORDER BY id DESC")
    products = [dict(row) for row in cursor.fetchall()]
    
    for p in products:
        cursor.execute("SELECT price, timestamp FROM price_history WHERE product_id = ? ORDER BY timestamp ASC", (p['id'],))
        p['history'] = [dict(r) for r in cursor.fetchall()]

    conn.close()
    return jsonify(products)

@app.route('/api/products', methods=['POST'])
def add_product():
    data = request.json
    url = data.get('url')
    target_price = float(data.get('target_price', 0))

    if not url:
        return jsonify({"error": "URL is required"}), 400

    scraped = scrape_product(url)
    if not scraped:
        return jsonify({"error": "Could not fetch details from URL"}), 400

    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO products (title, url, target_price, current_price, image_url) VALUES (?, ?, ?, ?, ?)",
            (scraped['title'], url, target_price, scraped['price'], scraped['image_url'])
        )
        product_id = cursor.lastrowid
        cursor.execute(
            "INSERT INTO price_history (product_id, price) VALUES (?, ?)",
            (product_id, scraped['price'])
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "Product already exists in tracker"}), 400

    conn.close()
    return jsonify({"message": "Product tracked successfully!"})

@app.route('/api/products/<int:product_id>', methods=['DELETE'])
def delete_product(product_id):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM products WHERE id = ?", (product_id,))
    conn.commit()
    conn.close()
    return jsonify({"message": "Product removed"})

if __name__ == '__main__':
    init_db()
    app.run(debug=True, port=5000)