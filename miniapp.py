import os
import json
import threading
import asyncio
from flask import Flask, request, jsonify, Response
from flask_cors import CORS
from pymongo import MongoClient
from bson import ObjectId, json_util
from datetime import datetime
from dotenv import load_dotenv
from telegram import (
    Update,
    WebAppInfo,
    KeyboardButton,
    ReplyKeyboardMarkup,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# --------------------------
# Env & Config
# --------------------------
load_dotenv()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
BASE_URL = os.getenv("BASE_URL", "http://localhost:5000")
PORT = int(os.getenv('PORT', 5000))

if not BOT_TOKEN:
    raise RuntimeError("Missing TELEGRAM_BOT_TOKEN in .env")

# --------------------------
# Flask App Setup
# --------------------------
app = Flask(__name__)
CORS(app)  # Enable CORS for all routes

# MongoDB Connection
try:
    mongo_uri = os.getenv('MONGODB_URI', 'mongodb://localhost:27017/')
    client = MongoClient(mongo_uri)
    db = client['flash-api']  # Use database name directly
    orders_collection = db['orders']
    print("✅ Connected to MongoDB successfully")
except Exception as e:
    print(f"❌ MongoDB connection error: {e}")

# Custom JSON encoder to handle ObjectId and datetime
class JSONEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, ObjectId):
            return str(obj)
        if isinstance(obj, datetime):
            return obj.isoformat()
        return super().default(obj)

app.json_encoder = JSONEncoder

# --------------------------
# API Routes
# --------------------------
@app.route('/api/orders', methods=['POST'])
def create_order():
    try:
        data = request.get_json()
        print("Received order data:", data)  # Debug log
        
        # Extract fields from request
        customer_name = data.get('customerName')
        email = data.get('email')
        phone_number = data.get('phoneNumber')
        delivery_address = data.get('deliveryAddress')
        province = data.get('province')
        items = data.get('items')
        subtotal = data.get('subtotal')
        delivery_fee = data.get('deliveryFee', 2.00)
        total = data.get('total')
        
        # Basic validation
        if not all([customer_name, email, phone_number, delivery_address, province]):
            return jsonify({'error': 'Missing required customer fields'}), 400
        
        if not items or len(items) == 0:
            return jsonify({'error': 'Order must contain at least one item'}), 400
        
        # Create order document
        order = {
            'customerName': customer_name,
            'email': email,
            'phoneNumber': phone_number,
            'deliveryAddress': delivery_address,
            'province': province,
            'items': items,
            'subtotal': float(subtotal),
            'deliveryFee': float(delivery_fee),
            'total': float(total),
            'status': 'pending',
            'createdAt': datetime.utcnow()
        }
        
        # Insert into MongoDB
        result = orders_collection.insert_one(order)
        order_id = str(result.inserted_id)
        
        print(f"Order created with ID: {order_id}")  # Debug log
        
        return jsonify({
            'message': 'Order created successfully',
            'orderId': order_id
        }), 201
        
    except Exception as e:
        print(f'Error creating order: {e}')
        return jsonify({'error': 'Internal server error', 'details': str(e)}), 500

@app.route('/api/orders', methods=['GET'])
def get_orders():
    try:
        # Get all orders, sorted by creation date (newest first)
        orders = list(orders_collection.find().sort('createdAt', -1))
        print(f"Found {len(orders)} orders")  # Debug log
        
        # Convert using json_util for proper BSON serialization
        orders_json = json.loads(json_util.dumps(orders))
        
        return jsonify(orders_json)
    except Exception as e:
        print(f'Error fetching orders: {e}')
        return jsonify({'error': 'Internal server error', 'details': str(e)}), 500

@app.route('/api/orders/<order_id>', methods=['GET'])
def get_order(order_id):
    try:
        # Validate ObjectId format
        if not ObjectId.is_valid(order_id):
            return jsonify({'error': 'Invalid order ID format'}), 400
        
        # Find order by ID
        order = orders_collection.find_one({'_id': ObjectId(order_id)})
        
        if not order:
            return jsonify({'error': 'Order not found'}), 404
        
        # Convert using json_util
        order_json = json.loads(json_util.dumps(order))
        
        return jsonify(order_json)
    except Exception as e:
        print(f'Error fetching order: {e}')
        return jsonify({'error': 'Internal server error', 'details': str(e)}), 500

@app.route('/health', methods=['GET'])
def health_check():
    try:
        # Test MongoDB connection
        db.command('ping')
        return jsonify({
            'status': 'OK', 
            'message': 'Server and database are running',
            'database': 'Connected'
        })
    except Exception as e:
        return jsonify({
            'status': 'Error', 
            'message': 'Server is running but database connection failed',
            'database': str(e)
        }), 500

@app.route('/api/health', methods=['GET'])
def api_health_check():
    return health_check()

# --------------------------
# Telegram Bot Handlers
# --------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user.first_name or "there"

    # Reply keyboard button that opens the WebApp (Mini App)
    kb = [
        [KeyboardButton(text="🛍️ Open Mini Shop", web_app=WebAppInfo(url=f"{BASE_URL}/"))]
    ]
    await update.message.reply_text(
        f"Hi {user}! Tap the button to open the Mini Shop.",
        reply_markup=ReplyKeyboardMarkup(kb, resize_keyboard=True)
    )

    # Inline button variant (also opens the WebApp)
    inline = InlineKeyboardMarkup.from_button(
        InlineKeyboardButton("Open Mini Shop", web_app=WebAppInfo(url=f"{BASE_URL}/"))
    )
    await update.message.reply_text("Or use the inline button:", reply_markup=inline)

async def handle_webapp_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Telegram sends WebApp data inside message.web_app_data.data as a JSON string
    when the WebApp calls Telegram.WebApp.sendData(...).
    """
    msg = update.effective_message
    if msg and getattr(msg, "web_app_data", None) and msg.web_app_data.data:
        try:
            data = json.loads(msg.web_app_data.data)
        except Exception:
            data = {"raw": msg.web_app_data.data}

        # Simple router
        dtype = data.get("type")
        if dtype == "checkout":
            cart = data.get("cart", [])
            total = data.get("total", 0)
            currency = data.get("currency", "USD")

            lines = [f"🧾 *Order Summary*"]
            for it in cart:
                lines.append(f"- {it['name']} × {it['qty']} = ${it['price']*it['qty']:.2f}")
            lines.append(f"\n*Total:* {total:.2f} {currency}")

            await msg.reply_markdown_v2("\n".join(lines))

            # TODO: Start payment flow, save order, etc.
            # e.g., call your backend or payment gateway here.

        else:
            await msg.reply_text(f"Received data: {json.dumps(data)[:400]}")

    # Also echo normal text (optional)
    elif msg and msg.text:
        await msg.reply_text(f"Echo: {msg.text[:300]}")

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Commands:\n"
        "/start – open the mini app\n"
        "Send from the mini app to see checkout demo."
    )

def run_bot():
    # Create a new event loop for this thread
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    # Build application without job queue (to avoid scheduler issues)
    bot_app = Application.builder().token(BOT_TOKEN).build()
    bot_app.add_handler(CommandHandler("start", start))
    bot_app.add_handler(CommandHandler("help", help_cmd))

    # Catch any message and check if it carries web_app_data
    bot_app.add_handler(MessageHandler(filters.ALL, handle_webapp_data))

    # Run the bot
    print("🤖 Starting Telegram bot...")
    bot_app.run_polling(allowed_updates=Update.ALL_TYPES)

def run_flask():
    print(f"🚀 Starting Flask server on port {PORT}")
    # Disable debug mode and reloader for thread safety
    app.run(debug=False, host='0.0.0.0', port=PORT, use_reloader=False)

if __name__ == "__main__":
    # Run Flask server and Telegram bot side-by-side
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    
    flask_thread.start()
    bot_thread.start()
    
    # Keep main thread alive
    try:
        flask_thread.join()
        bot_thread.join()
    except KeyboardInterrupt:
        print("Shutting down...")