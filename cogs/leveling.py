import builtins
import discord
from discord.ext import commands, tasks
from discord import app_commands
from datetime import datetime
import random
from utils import load, save, ok, err, info, medal

# ── XP Изчисления ──────────────────────────────────────────
def xp_for_level(level):
    return 5 * (level ** 2) + 50 * level + 100

def total_xp_for_level(level):
    return sum(xp_for_level(i) for i in range(level))

def get_level(xp):
    level = 0
    while xp >= total_xp_for_level(level + 1):
        level += 1
        if level > 500: break
    return level

def xp_progress(xp):
    level = get_level(xp)
    cur = xp - total_xp_for_level(level)
    needed = xp_for_level(level)
    return level, cur, needed

def bar(cur, total, length=12):
    filled = round((cur / total) * length) if total > 0 else 0
    return "█" * filled + "░" * (length - filled)

XP_CD = {}       # Коулдаун за текстови съобщения
VOICE_LAST_CHECK = {} # Следене кога последно е дадено Voice XP

class Leveling(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.voice_xp_ticker.start() # Стартира фоновата задача за Voice XP

    def cog_unload(self):
        self.voice_xp_ticker.cancel()

    # ── Изчисляване на Boosters (Общо за Text и Voice) ────
    def calculate_multipliers(self, member, channel, cfg):
        multiplier = 1.0
        stack_boosters = cfg.get('stack_boosters', True)
        
        # 1. Role Boosters
        highest_role_bonus = 0
        role_boosters = cfg.get('role_boosters', {}) # Структура: {"ID_РОЛЯ": ПРОЦЕНТ}
        for role_id_str, percentage in role_boosters.items():
            if any(r.id == int(role_id_str) for r in member.roles):
                if stack_boosters:
                    multiplier += (percentage / 100)
                else:
                    if (percentage / 100) > highest_role_bonus:
                        highest_role_bonus = percentage / 100
                        
        if not stack_boosters and highest_role_bonus > 0:
            multiplier += highest_role_bonus

        # 2. Channel Boosters
        highest_ch_bonus = 0
        channel_boosters = cfg.get('channel_boosters', {}) # Структура: {"ID_КАНАЛ": ПРОЦЕНТ}
        ch_id_str = str(channel.id)
        if ch_id_str in channel_boosters:
            percentage = channel_boosters[ch_id_str]
            if stack_boosters:
                multiplier += (percentage / 100)
            else:
                highest_ch_bonus = percentage / 100

        if not stack_boosters and highest_ch_bonus > 0 and (highest_ch_bonus > highest_role_bonus):
            # Ако не се стакват, взимаме по-големия от двата бонуса (роля или канал)
            multiplier = 1.0 + highest_ch_bonus
            
        return multiplier

    # ── Проверка за Level Up и даване на Роли ──────────────
    async def process_level_up(self, member, guild, entry, old_level, new_level, cfg):
        if new_level <= old_level:
            return

        # Намиране на правилния канал за съобщението
        ch = self.bot.get_channel(cfg.get('level_channel'))
        
        if cfg.get('enable_levelup_message', True):
            custom_msg = cfg.get('levelup_message', "GG {user.mention}! You just leveled up to **Level {level}**! 🚀")
            formatted_msg = custom_msg.replace("{user.mention}", member.mention)\
                                      .replace("{user.name}", member.display_name)\
                                      .replace("{level}", str(new_level))

            em = discord.Embed(title="🎉 Level Up!", description=formatted_msg, color=discord.Color.gold())
            em.set_thumbnail(url=member.display_avatar.url)
            lv, cur, needed = xp_progress(entry['xp'])
            em.add_field(name="Progress", value=f"`{bar(cur, needed)}` {cur}/{needed} XP")
            
            # Ако няма изрично настроен канал, пращаме в системния или където е станало събитието
            target_channel = ch or guild.system_channel
            if target_channel:
                try: await target_channel.send(embed=em)
                except: pass

        # Раздаване на Role Rewards
        lr = load('levelroles.json').get(str(guild.id), {})
        role_id = lr.get(str(new_level))
        if role_id:
            role = guild.get_role(role_id)
            if role:
                try: await member.add_roles(role)
                except: pass

    # ── Текстово XP ────────────────────────────────────────
    async def add_text_xp(self, message):
        uid = str(message.author.id)
        gid = str(message.guild.id)
        now = datetime.now()
        key = f"{gid}:{uid}"

        cfg = load('config.json').get(gid, {})
        
        # Проверка дали Текстовото XP е включено
        if not cfg.get('enable_message_xp', True):
            return

        # XP Restrictions (Забранени канали и роли)
        if message.channel.id in cfg.get('no_xp_channels', []):
            return
        if any(role.id in cfg.get('no_xp_roles', []) for role in message.author.roles):
            return

        # Cooldown проверка
        cooldown_sec = cfg.get('message_cooldown', 60)
        if key in XP_CD and (now - XP_CD[key]).total_seconds() < cooldown_sec:
            return
        XP_CD[key] = now

        levels = load('levels.json')
        levels.setdefault(gid, {})
        entry = levels[gid].get(uid, {'xp': 0, 'name': message.author.display_name})
        old_level = get_level(entry['xp'])
        
        # Генериране на базово XP
        min_xp = cfg.get('min_xp', 15)
        max_xp = cfg.get('max_xp', 25)
        xp_to_add = random.randint(min_xp, max_xp)

        # Множители (Boosters)
        multiplier = self.calculate_multipliers(message.author, message.channel, cfg)

        # Effort Booster логика (Бонус за дълги съобщения)
        if cfg.get('enable_effort_booster', False):
            req_words = cfg.get('effort_words', 20)
            req_chars = cfg.get('effort_chars', 100)
            effort_mult = cfg.get('effort_multiplier', 1.2)
            
            words_count = len(message.content.split())
            chars_count = len(message.content)
            
            if words_count >= req_words and chars_count >= req_chars:
                multiplier *= effort_mult

        entry['xp'] += round(xp_to_add * multiplier)
        entry['name'] = message.author.display_name
        new_level = get_level(entry['xp'])
        
        levels[gid][uid] = entry
        save('levels.json', levels)
        if hasattr(builtins, "refresh_bot_cache"): builtins.refresh_bot_cache()

        await self.process_level_up(message.author, message.guild, entry, old_level, new_level, cfg)

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not message.guild: return
        await self.add_text_xp(message)

    # ── Гласово (Voice) XP ──────────────────────────────────
    @tasks.loop(seconds=15) # Върти се често, но дава XP спрямо cooldown настройките
    async def voice_xp_ticker(self):
        now = datetime.now()
        levels_data = None  # Зареждаме само при нужда, за да пестим диска
        
        for guild in self.bot.guilds:
            gid = str(guild.id)
            cfg = load('config.json').get(gid, {})
            
            # Проверка дали Voice XP системата е пусната
            if not cfg.get('enable_voice_xp', False):
                continue
                
            voice_cooldown = cfg.get('voice_cooldown', 60) # секунди интервал за даване на XP
            min_xp = cfg.get('voice_min_xp', 10)
            max_xp = cfg.get('voice_max_xp', 20)
            min_members = cfg.get('voice_min_members', 2)
            ignore_deaf_mute = cfg.get('voice_ignore_muted', True) # Дали да спира XP, ако са Mute/Deaf

            for vc in guild.voice_channels:
                # Махаме ботовете от сметката за хора в канала
                active_members = [m for m in vc.members if not m.bot]
                
                if len(active_members) < min_members:
                    continue

                for member in active_members:
                    # Проверка за заглушаване (Ако настройката изисква активност)
                    if ignore_deaf_mute and (member.voice.self_mute or member.voice.self_deaf or member.voice.mute or member.voice.deaf):
                        continue
                        
                    # Проверка за No XP Roles
                    if any(role.id in cfg.get('no_xp_roles', []) for role in member.roles):
                        continue

                    v_key = f"{gid}:{member.id}"
                    if v_key in VOICE_LAST_CHECK:
                        if (now - VOICE_LAST_CHECK[v_key]).total_seconds() < voice_cooldown:
                            continue
                            
                    VOICE_LAST_CHECK[v_key] = now

                    if levels_data is None:
                        levels_data = load('levels.json')
                    
                    levels_data.setdefault(gid, {})
                    entry = levels_data[gid].get(str(member.id), {'xp': 0, 'name': member.display_name})
                    old_level = get_level(entry['xp'])
                    
                    base_xp = random.randint(min_xp, max_xp)
                    mult = self.calculate_multipliers(member, vc, cfg)
                    
                    entry['xp'] += round(base_xp * mult)
                    entry['name'] = member.display_name
                    new_level = get_level(entry['xp'])
                    
                    levels_data[gid][str(member.id)] = entry
                    
                    # Стартираме нивата, ако има качване
                    await self.process_level_up(member, guild, entry, old_level, new_level, cfg)

        if levels_data is not None:
            save('levels.json', levels_data)
            if hasattr(builtins, "refresh_bot_cache"): builtins.refresh_bot_cache()

    @voice_xp_ticker.before_loop
    async def before_voice_ticker(self):
        await self.bot.wait_until_ready()

    # ── Слаш Команди (/rank, /leaderboard и т.н.) ─────────
    @app_commands.command(name="rank", description="View your or someone's rank")
    @app_commands.describe(member="Who to check")
    async def rank(self, interaction: discord.Interaction, member: discord.Member = None):
        member = member or interaction.user
        gid, uid = str(interaction.guild.id), str(member.id)
        levels = load('levels.json')
        entry = levels.get(gid, {}).get(uid, {'xp': 0})
        xp = entry['xp']
        level, cur, needed = xp_progress(xp)
        guild_data = levels.get(gid, {})
        sorted_users = sorted(guild_data.items(), key=lambda x: x[1]['xp'], reverse=True)
        rank_pos = next((i+1 for i,(id,_) in enumerate(sorted_users) if id == uid), '?')
        
        em = discord.Embed(color=member.color or discord.Color.purple())
        em.set_author(name=f"{member.display_name}'s Rank", icon_url=member.display_avatar.url)
        em.add_field(name="🏆 Rank",  value=f"#{rank_pos}")
        em.add_field(name="⭐ Level", value=f"**{level}**")
        em.add_field(name="✨ XP",    value=f"{xp:,}")
        em.add_field(name="📊 Progress", value=f"`{bar(cur, needed)}` {cur}/{needed} XP", inline=False)
        em.set_thumbnail(url=member.display_avatar.url)
        await interaction.response.send_message(embed=em)

    @app_commands.command(name="leaderboard", description="Show the level leaderboard")
    async def leaderboard(self, interaction: discord.Interaction):
        gid = str(interaction.guild.id)
        levels = load('levels.json')
        guild_data = levels.get(gid, {})
        if not guild_data:
            return await interaction.response.send_message(embed=err("No level data yet!"))
        sorted_users = sorted(guild_data.items(), key=lambda x: x[1]['xp'], reverse=True)[:10]
        em = discord.Embed(title="⭐ Level Leaderboard", color=discord.Color.gold())
        desc = ""
        for i, (uid, data) in enumerate(sorted_users):
            level = get_level(data['xp'])
            desc += f"{medal(i)} **{data['name']}** — Level {level} ({data['xp']:,} XP)\n"
        em.description = desc
        await interaction.response.send_message(embed=em)

    @app_commands.command(name="setlevelchannel", description="Set channel for level-up messages")
    @app_commands.describe(channel="The channel")
    @app_commands.default_permissions(administrator=True)
    async def setlevelchannel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        cfg = load('config.json')
        cfg.setdefault(str(interaction.guild.id), {})['level_channel'] = channel.id
        save('config.json', cfg)
        await interaction.response.send_message(embed=ok("Level Channel Set!", f"Level-up messages → {channel.mention}"))

    @app_commands.command(name="levelrole", description="Manage level roles")
    @app_commands.describe(action="add / remove / list", level="Level number", role="Role to give")
    @app_commands.default_permissions(administrator=True)
    async def levelrole(self, interaction: discord.Interaction, action: str, level: int = None, role: discord.Role = None):
        gid = str(interaction.guild.id)
        lr = load('levelroles.json')
        lr.setdefault(gid, {})
        if action == 'add':
            if not level or not role:
                return await interaction.response.send_message(embed=err("Provide level and role!"))
            lr[gid][str(level)] = role.id
            save('levelroles.json', lr)
            await interaction.response.send_message(embed=ok(f"Level Role Set!", f"{role.mention} given at **Level {level}**"))
        elif action == 'remove':
            if not level:
                return await interaction.response.send_message(embed=err("Provide a level!"))
            if lr[gid].pop(str(level), None):
                save('levelroles.json', lr)
                await interaction.response.send_message(embed=ok("Removed!"))
            else:
                await interaction.response.send_message(embed=err("No role for that level!"))
        elif action == 'list':
            if not lr[gid]:
                return await interaction.response.send_message(embed=info("Level Roles", "No level roles set!"))
            em = discord.Embed(title="🎭 Level Roles", color=discord.Color.purple())
            desc = ""
            for lvl, rid in sorted(lr[gid].items(), key=lambda x: int(x[0])):
                role_obj = interaction.guild.get_role(rid)
                desc += f"Level **{lvl}** → {role_obj.mention if role_obj else f'<@&{rid}>'}\n"
            em.description = desc
            await interaction.response.send_message(embed=em)
        else:
            await interaction.response.send_message(embed=err("Use `add`, `remove`, or `list`"))

    @app_commands.command(name="setxp", description="Set XP for a member (Admin)")
    @app_commands.describe(member="Target member", xp="XP amount")
    @app_commands.default_permissions(administrator=True)
    async def setxp(self, interaction: discord.Interaction, member: discord.Member, xp: int):
        gid, uid = str(interaction.guild.id), str(member.id)
        levels = load('levels.json')
        levels.setdefault(gid, {})
        entry = levels[gid].get(uid, {'xp': 0, 'name': member.display_name})
        entry['xp'] = max(0, xp)
        entry['name'] = member.display_name
        levels[gid][uid] = entry
        save('levels.json', levels)
        if hasattr(builtins, "refresh_bot_cache"): builtins.refresh_bot_cache()
        await interaction.response.send_message(embed=ok("XP Set!", f"{member.mention} → **{xp:,} XP** (Level {get_level(xp)})"))

    @app_commands.command(name="resetxp", description="Reset XP for a member (Admin)")
    @app_commands.describe(member="Target member")
    @app_commands.default_permissions(administrator=True)
    async def resetxp(self, interaction: discord.Interaction, member: discord.Member):
        gid, uid = str(interaction.guild.id), str(member.id)
        levels = load('levels.json')
        if levels.get(gid, {}).pop(uid, None):
            save("levels.json", levels)
            if hasattr(builtins, "refresh_bot_cache"): builtins.refresh_bot_cache()
            await interaction.response.send_message(embed=ok(f"Reset XP for {member.display_name}"))
        else:
            await interaction.response.send_message(embed=err("No data found!"))

async def setup(bot):
    await bot.add_cog(Leveling(bot))