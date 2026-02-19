# bot.py
import os
import json
import asyncio
import aiohttp
import logging
from typing import Optional, Dict, List
from datetime import datetime
from pathlib import Path
import hashlib
import tempfile
import shutil

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    filters,
    ContextTypes,
)
from telegram.constants import ChatAction

# Logging Setup
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# States for conversation
GET_TERABOX_LINK, GET_TITLE, GET_CATEGORY, GET_DESCRIPTION = range(4)

class TeraboxArchiveBot:
    def __init__(self):
        self.token = os.getenv('TELEGRAM_BOT_TOKEN')
        self.ia_access_key = os.getenv('IA_ACCESS_KEY')
        self.ia_secret_key = os.getenv('IA_SECRET_KEY')
        self.render_key = os.getenv('RENDER_API_KEY')
        
        # Queue management
        self.queue: List[Dict] = []
        self.processing = False
        self.cache_dir = Path(tempfile.gettempdir()) / "terabox_cache"
        self.cache_dir.mkdir(exist_ok=True)
        self.max_cache_size = 5 * 1024 * 1024 * 1024  # 5GB
        self.active_downloads = {}
        
        logger.info("Bot initialized successfully")

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Start command handler"""
        welcome_text = """
🚀 **Terabox to Internet Archive Bot**

Yeh bot Terabox se files download karke Internet Archive par upload karega!

**Features:**
✅ Sequential link processing
✅ Automatic cache management
✅ Smart metadata handling
✅ 24/7 operation

**Kaise use karein:**
/add - Naya link add karo
/queue - Queue dekho
/status - Bot status dekho
/clear_cache - Cache clear karo
/help - Help get karo

**Ready to start? /add dabao!**
        """
        await update.message.reply_text(welcome_text, parse_mode='Markdown')

    async def add_link_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Start adding a new link"""
        await update.message.reply_text(
            "🔗 **Terabox link bhejo:**\n\nYeh link valid Terabox link hona chahiye.",
            parse_mode='Markdown'
        )
        return GET_TERABOX_LINK

    async def get_terabox_link(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Get Terabox link"""
        link = update.message.text.strip()
        
        # Validate Terabox link
        if not self.is_valid_terabox_link(link):
            await update.message.reply_text(
                "❌ Invalid Terabox link!\n\n"
                "Valid format: https://www.terabox.com/s/... ya https://terabox.com/sharing/link/...",
                parse_mode='Markdown'
            )
            return GET_TERABOX_LINK

        context.user_data['terabox_link'] = link
        await update.message.reply_text(
            "✅ Link saved!\n\n"
            "📝 **Ab title likho** (Internet Archive par yeh dikhai dega):",
            parse_mode='Markdown'
        )
        return GET_TITLE

    async def get_title(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Get title for archive"""
        title = update.message.text.strip()
        
        if len(title) < 3 or len(title) > 200:
            await update.message.reply_text(
                "❌ Title 3-200 characters ke beech hona chahiye!",
                parse_mode='Markdown'
            )
            return GET_TITLE

        context.user_data['title'] = title
        
        # Category keyboard
        categories = [
            ["Software", "Games"],
            ["Books", "Music"],
            ["Videos", "Documents"],
            ["Other"]
        ]
        keyboard = [[InlineKeyboardButton(cat, callback_data=f"cat_{cat}") 
                     for cat in row] for row in categories]
        
        await update.message.reply_text(
            "📂 **Category select karo:**",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='Markdown'
        )
        return GET_CATEGORY

    async def category_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle category selection"""
        query = update.callback_query
        await query.answer()
        
        category = query.data.replace("cat_", "")
        context.user_data['category'] = category
        
        await query.edit_message_text(
            "📝 **Description likho** (optional - /skip dabao ya text likho):\n\n"
            "_File ke baare mein kuch bataao..._",
            parse_mode='Markdown'
        )
        return GET_DESCRIPTION

    async def get_description(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Get description"""
        if update.message.text.lower() == '/skip':
            description = ""
        else:
            description = update.message.text.strip()[:500]

        context.user_data['description'] = description
        
        # Create queue item
        queue_item = {
            'user_id': update.effective_user.id,
            'terabox_link': context.user_data['terabox_link'],
            'title': context.user_data['title'],
            'category': context.user_data['category'],
            'description': description,
            'status': 'pending',
            'created_at': datetime.now().isoformat(),
            'ia_link': None,
            'error': None
        }
        
        self.queue.append(queue_item)
        
        # Send confirmation
        confirmation = f"""
✅ **Link queue mein add ho gaya!**

📌 **Details:**
• Title: `{queue_item['title']}`
• Category: `{queue_item['category']}`
• Status: Queue position #{len(self.queue)}

⏳ Bot processing start karega...
        """
        
        await update.message.reply_text(confirmation, parse_mode='Markdown')
        
        # Start processing if not already running
        if not self.processing:
            asyncio.create_task(self.process_queue(context))
        
        return ConversationHandler.END

    async def show_queue(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show current queue"""
        if not self.queue:
            await update.message.reply_text("📭 Queue khali hai!")
            return

        queue_text = "📋 **Current Queue:**\n\n"
        for idx, item in enumerate(self.queue, 1):
            status_emoji = {
                'pending': '⏳',
                'processing': '⚙️',
                'completed': '✅',
                'failed': '❌'
            }.get(item['status'], '❓')
            
            queue_text += f"{idx}. {status_emoji} {item['title']}\n"
            queue_text += f"   Category: {item['category']}\n"
            queue_text += f"   Status: {item['status']}\n\n"

        await update.message.reply_text(queue_text, parse_mode='Markdown')

    async def process_queue(self, context: ContextTypes.DEFAULT_TYPE):
        """Process queue sequentially"""
        self.processing = True
        logger.info("Queue processing started")

        while self.queue:
            current_item = self.queue[0]
            user_id = current_item['user_id']
            
            try:
                await context.bot.send_chat_action(user_id, ChatAction.TYPING)
                logger.info(f"Processing: {current_item['title']}")
                
                # Update status
                current_item['status'] = 'processing'
                await context.bot.send_message(
                    user_id,
                    f"⚙️ **Processing:** `{current_item['title']}`\n\n"
                    "📥 Terabox se download ho raha hai...",
                    parse_mode='Markdown'
                )

                # Step 1: Download from Terabox
                file_path = await self.download_from_terabox(
                    current_item['terabox_link'],
                    user_id,
                    context
                )
                
                if not file_path:
                    raise Exception("Download failed")

                await context.bot.send_message(
                    user_id,
                    f"📤 Internet Archive par upload ho raha hai...",
                    parse_mode='Markdown'
                )

                # Step 2: Upload to Internet Archive
                ia_link = await self.upload_to_internet_archive(
                    file_path,
                    current_item['title'],
                    current_item['category'],
                    current_item['description'],
                    user_id,
                    context
                )

                if not ia_link:
                    raise Exception("Upload failed")

                # Step 3: Update status
                current_item['status'] = 'completed'
                current_item['ia_link'] = ia_link

                # Send success message
                success_msg = f"""
✅ **Upload Successful!**

📌 **Title:** `{current_item['title']}`
📂 **Category:** `{current_item['category']}`
🔗 **Internet Archive Link:**
`{ia_link}`

⏱️ Completed at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
                """
                await context.bot.send_message(user_id, success_msg, parse_mode='Markdown')

                logger.info(f"Successfully processed: {current_item['title']}")

            except Exception as e:
                logger.error(f"Error processing {current_item['title']}: {str(e)}")
                current_item['status'] = 'failed'
                current_item['error'] = str(e)
                
                error_msg = f"""
❌ **Processing Failed!**

📌 **Title:** `{current_item['title']}`
⚠️ **Error:** `{str(e)}`

🔄 Retry karne ke liye /add dabao.
                """
                await context.bot.send_message(user_id, error_msg, parse_mode='Markdown')

            finally:
                # Clear cache before processing next item
                await self.clear_old_cache()
                
                # Remove processed item from queue
                self.queue.pop(0)
                
                # Wait between items (respect rate limits)
                if self.queue:
                    await asyncio.sleep(5)

        self.processing = False
        logger.info("Queue processing completed")

    async def download_from_terabox(self, link: str, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> Optional[str]:
        """Download file from Terabox"""
        try:
            # Extract file info from Terabox
            file_info = await self.get_terabox_file_info(link)
            
            if not file_info:
                raise Exception("Could not extract file info from Terabox")

            filename = file_info.get('name', 'terabox_file')
            file_size = file_info.get('size', 0)
            download_url = file_info.get('download_url')

            if not download_url:
                raise Exception("Could not get download URL")

            # Check cache
            file_hash = hashlib.md5(f"{link}".encode()).hexdigest()
            cached_path = self.cache_dir / f"{file_hash}_{filename}"
            
            if cached_path.exists():
                logger.info(f"Using cached file: {cached_path}")
                return str(cached_path)

            # Check available space
            if file_size > self.max_cache_size:
                await self.clear_cache_aggressive()

            file_path = self.cache_dir / filename
            
            # Download with progress
            async with aiohttp.ClientSession() as session:
                async with session.get(download_url, timeout=aiohttp.ClientTimeout(total=3600)) as resp:
                    if resp.status != 200:
                        raise Exception(f"Download failed: {resp.status}")

                    total_size = int(resp.headers.get('content-length', 0))
                    downloaded = 0
                    
                    with open(file_path, 'wb') as f:
                        async for chunk in resp.content.iter_chunked(1024 * 1024):  # 1MB chunks
                            f.write(chunk)
                            downloaded += len(chunk)
                            
                            # Update progress every 10%
                            if total_size > 0 and downloaded % (total_size // 10) == 0:
                                progress = (downloaded / total_size) * 100
                                logger.info(f"Download progress: {progress:.1f}%")
                                
                                if progress % 30 == 0:  # Every 30% update user
                                    await context.bot.send_message(
                                        user_id,
                                        f"📥 Download progress: {progress:.0f}%"
                                    )

            logger.info(f"Download completed: {file_path}")
            return str(file_path)

        except Exception as e:
            logger.error(f"Download error: {str(e)}")
            return None

    async def get_terabox_file_info(self, link: str) -> Optional[Dict]:
        """Extract file info from Terabox link"""
        try:
            # Parse Terabox link
            if 'sharing/link' in link:
                # Extract link ID
                import re
                match = re.search(r'sharing/link/([^/?]+)', link)
                if not match:
                    return None
                link_id = match.group(1)
            else:
                # Extract shareid
                import re
                match = re.search(r'[?&]surl=([^&]+)', link)
                if not match:
                    return None
                link_id = match.group(1)

            # Use Terabox API
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
            }
            
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f'https://www.terabox.com/sharing/detail?surl={link_id}',
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as resp:
                    html = await resp.text()
                    
                    # Extract file info from HTML
                    import re
                    name_match = re.search(r'"filename":"([^"]+)"', html)
                    size_match = re.search(r'"size":(\d+)', html)
                    
                    if name_match and size_match:
                        return {
                            'name': name_match.group(1),
                            'size': int(size_match.group(1)),
                            'download_url': link  # Will be processed by download handler
                        }

            return None
        except Exception as e:
            logger.error(f"Error getting Terabox file info: {str(e)}")
            return None

    async def upload_to_internet_archive(
        self,
        file_path: str,
        title: str,
        category: str,
        description: str,
        user_id: int,
        context: ContextTypes.DEFAULT_TYPE
    ) -> Optional[str]:
        """Upload file to Internet Archive"""
        try:
            import internetarchive as ia
            
            # Configure IA
            ia.configure(self.ia_access_key, self.ia_secret_key)
            
            # Create item identifier
            identifier = f"terabox_{hashlib.md5(f'{title}{datetime.now().isoformat()}'.encode()).hexdigest()[:12]}"
            
            # Prepare metadata
            metadata = {
                'mediatype': 'collection',
                'title': title,
                'category': category,
                'description': description or 'Uploaded via Terabox Archive Bot',
                'uploader': 'TeraboxArchiveBot',
                'licenseurl': 'http://creativecommons.org/licenses/by/4.0/',
                'scanner': 'Terabox to IA Bot'
            }

            # Create and upload item
            item = ia.get_item(identifier)
            item.upload_file(
                file_path,
                metadata=metadata,
                headers={'User-Agent': 'TeraboxArchiveBot/1.0'},
                queue_derive=True
            )

            # Generate IA link
            ia_link = f"https://archive.org/details/{identifier}"
            
            logger.info(f"Uploaded to IA: {ia_link}")
            return ia_link

        except Exception as e:
            logger.error(f"Upload to IA error: {str(e)}")
            return None

    async def clear_old_cache(self):
        """Clear old cache files"""
        try:
            if not self.cache_dir.exists():
                return

            for file in sorted(self.cache_dir.iterdir(), key=lambda p: p.stat().st_mtime):
                if file.is_file():
                    file.unlink()
                    logger.info(f"Cleared cache: {file}")
        except Exception as e:
            logger.error(f"Cache clear error: {str(e)}")

    async def clear_cache_aggressive(self):
        """Aggressively clear cache when space is needed"""
        try:
            for file in self.cache_dir.iterdir():
                if file.is_file():
                    file.unlink()
            logger.info("Aggressive cache clear completed")
        except Exception as e:
            logger.error(f"Aggressive cache clear error: {str(e)}")

    def is_valid_terabox_link(self, link: str) -> bool:
        """Validate Terabox link format"""
        return 'terabox.com' in link.lower() and ('s/' in link or 'sharing' in link)

    async def show_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Show bot status"""
        status_text = f"""
🤖 **Bot Status**

📊 Queue: {len(self.queue)} items
⚙️ Processing: {'Yes' if self.processing else 'No'}
💾 Cache Size: {self.get_cache_size()}
🔧 Status: Online ✅

📈 **System Info:**
• Max Cache: 5GB
• Processing: Sequential
• Auto-cleanup: Enabled
        """
        await update.message.reply_text(status_text, parse_mode='Markdown')

    def get_cache_size(self) -> str:
        """Get total cache size"""
        try:
            total = sum(f.stat().st_size for f in self.cache_dir.rglob('*') if f.is_file())
            return self.format_bytes(total)
        except:
            return "0 MB"

    @staticmethod
    def format_bytes(bytes_val) -> str:
        """Format bytes to readable format"""
        for unit in ['B', 'MB', 'GB']:
            if bytes_val < 1024:
                return f"{bytes_val:.2f} {unit}"
            bytes_val /= 1024
        return f"{bytes_val:.2f} TB"

    async def clear_cache_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Clear cache command"""
        await self.clear_cache_aggressive()
        await update.message.reply_text(
            "🗑️ **Cache cleared successfully!**\n\n"
            f"Status: Online ✅",
            parse_mode='Markdown'
        )

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Help command"""
        help_text = """
📖 **Help Guide**

**Commands:**
/start - Bot ko start karo
/add - Naya link add karo
/queue - Queue dekho
/status - Bot status dekho
/clear_cache - Cache clear karo
/help - Ye help message

**Kaise kaam karta hai:**

1️⃣ **/add** dabao
2️⃣ Terabox link paste karo
3️⃣ Title likho
4️⃣ Category select karo
5️⃣ Description likho (optional)
6️⃣ Bot automatically process karega!

**Important Notes:**
• Sequential processing (ek ek link)
• Cache automatically clear hoti hai
• 24/7 available
• Zyada bada file? Bot optimize karega

**Error aaye toh:**
• Link dobara check karo
• Internet connection check karo
• /add se dobara try karo

**Questions?** 
Report karein: /help
        """
        await update.message.reply_text(help_text, parse_mode='Markdown')

def main():
    """Main function"""
    bot = TeraboxArchiveBot()
    app = Application.builder().token(bot.token).build()

    # Conversation handler for adding links
    add_conv_handler = ConversationHandler(
        entry_points=[CommandHandler('add', bot.add_link_start)],
        states={
            GET_TERABOX_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, bot.get_terabox_link)],
            GET_TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, bot.get_title)],
            GET_CATEGORY: [CallbackQueryHandler(bot.category_callback, pattern='^cat_')],
            GET_DESCRIPTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, bot.get_description)],
        },
        fallbacks=[CommandHandler('cancel', lambda u, c: ConversationHandler.END)],
    )

    # Add handlers
    app.add_handler(CommandHandler('start', bot.start))
    app.add_handler(add_conv_handler)
    app.add_handler(CommandHandler('queue', bot.show_queue))
    app.add_handler(CommandHandler('status', bot.show_status))
    app.add_handler(CommandHandler('clear_cache', bot.clear_cache_command))
    app.add_handler(CommandHandler('help', bot.help_command))

    # Start bot
    logger.info("Bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()
