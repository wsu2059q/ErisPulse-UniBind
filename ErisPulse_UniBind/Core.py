import json
import time
import uuid
import random
from typing import Optional, List, Dict

from ErisPulse import sdk
from ErisPulse.Core.Bases import BaseModule
from ErisPulse.Core.Event import command


class Main(BaseModule):
    min_sdk_version = "2.10.0"

    def __init__(self):
        self.sdk = sdk
        self.logger = sdk.logger.get_child("UniBind")
        self.storage = sdk.storage
        self._load_config()
        self._ensure_tables()

    @staticmethod
    def get_load_strategy():
        from ErisPulse.loaders import ModuleLoadStrategy
        return ModuleLoadStrategy(
            lazy_load=False,
            priority=0,
        )

    def _load_config(self):
        config = self.sdk.config.getConfig("UniBind")
        if not config:
            default_config = {
                "verify_code_expire": 300,
                "verify_code_length": 6,
                "max_accounts_per_user": 10,
            }
            self.sdk.config.setConfig("UniBind", default_config, immediate=True)
            self._config = default_config
        else:
            self._config = config

    @staticmethod
    def _row_to_dict(row, columns):
        if row is None:
            return None
        return dict(zip(columns, row))

    @staticmethod
    def _rows_to_dicts(rows, columns):
        if not rows:
            return []
        return [dict(zip(columns, r)) for r in rows]

    def _ensure_tables(self):
        if not self.storage.HasTable("unibind_users"):
            self.storage.CreateTable("unibind_users", {
                "aid": "TEXT PRIMARY KEY",
                "name": "TEXT",
                "avatar": "TEXT",
                "extra": "TEXT",
                "created_at": "REAL",
            })

        if not self.storage.HasTable("unibind_accounts"):
            self.storage.CreateTable("unibind_accounts", {
                "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
                "aid": "TEXT NOT NULL",
                "platform": "TEXT NOT NULL",
                "user_id": "TEXT NOT NULL",
                "name": "TEXT",
                "display_platform": "TEXT",
                "display_user_id": "TEXT",
                "force": "INTEGER DEFAULT 0",
                "created_at": "REAL",
            })

        if not self.storage.HasTable("unibind_verify"):
            self.storage.CreateTable("unibind_verify", {
                "code": "TEXT PRIMARY KEY",
                "aid": "TEXT NOT NULL",
                "platform": "TEXT NOT NULL",
                "user_id": "TEXT NOT NULL",
                "expires_at": "REAL NOT NULL",
            })

    async def on_load(self, event):
        self._register_commands()
        self._setup_middleware()
        self._start_cleanup_task()
        self.logger.info("UniBind 模块已加载")

    async def on_unload(self, event):
        self.logger.info("UniBind 模块已卸载")

    def _generate_code(self) -> str:
        length = self._config.get("verify_code_length", 6)
        max_attempt = 20
        for _ in range(max_attempt):
            code = "".join([str(random.randint(0, 9)) for _ in range(length)])
            exists = self.storage.Table("unibind_verify").Where("code = ?", code).Exists()
            if not exists:
                return code
        return "".join([str(random.randint(0, 9)) for _ in range(length + 2)])

    def _cleanup_expired_codes(self):
        now = time.time()
        self.storage.Table("unibind_verify").Delete().Where("expires_at < ?", now).Execute()

    def _start_cleanup_task(self):
        import asyncio
        async def _cleanup_loop():
            while True:
                await asyncio.sleep(60)
                try:
                    self._cleanup_expired_codes()
                except Exception as e:
                    self.logger.debug(f"清理过期验证码失败: {e}")
        asyncio.create_task(_cleanup_loop())

    _account_cols = ("aid", "name", "display_platform", "display_user_id", "force")

    def _get_account(self, platform: str, user_id: str) -> Optional[Dict]:
        row = self.storage.Table("unibind_accounts") \
            .Select(*self._account_cols) \
            .Where("platform = ? AND user_id = ?", platform, user_id) \
            .ExecuteOne()
        return self._row_to_dict(row, self._account_cols)

    _user_cols = ("aid", "name", "avatar", "extra", "created_at")

    def _get_user(self, aid: str) -> Optional[Dict]:
        row = self.storage.Table("unibind_users") \
            .Select(*self._user_cols) \
            .Where("aid = ?", aid) \
            .ExecuteOne()
        if row is None:
            return None
        result = self._row_to_dict(row, self._user_cols)
        if result.get("extra"):
            try:
                result["extra"] = json.loads(result["extra"])
            except (json.JSONDecodeError, TypeError):
                result["extra"] = {}
        else:
            result["extra"] = {}
        return result

    _accounts_list_cols = ("platform", "user_id", "name", "display_platform", "display_user_id", "force", "created_at")

    def _get_accounts_by_aid(self, aid: str) -> List[Dict]:
        rows = self.storage.Table("unibind_accounts") \
            .Select(*self._accounts_list_cols) \
            .Where("aid = ?", aid) \
            .OrderBy("created_at") \
            .Execute()
        return self._rows_to_dicts(rows, self._accounts_list_cols)

    def _count_accounts(self, aid: str) -> int:
        return self.storage.Table("unibind_accounts").Where("aid = ?", aid).Count()

    def _create_user(self, name: str) -> str:
        aid = str(uuid.uuid4())
        self.storage.Table("unibind_users").Insert({
            "aid": aid,
            "name": name,
            "avatar": "",
            "extra": "{}",
            "created_at": time.time(),
        }).Execute()
        return aid

    def _bind_account(self, aid: str, platform: str, user_id: str, name: str,
                      display_platform: str = None, display_user_id: str = None) -> bool:
        max_accounts = self._config.get("max_accounts_per_user", 10)
        if self._count_accounts(aid) >= max_accounts:
            return False

        self.storage.Table("unibind_accounts").Insert({
            "aid": aid,
            "platform": platform,
            "user_id": user_id,
            "name": name,
            "display_platform": display_platform or platform,
            "display_user_id": display_user_id or user_id,
            "force": 0,
            "created_at": time.time(),
        }).Execute()
        return True

    def _register_commands(self):
        @command("bind", help="创建身份或绑定到已有身份")
        async def cmd_bind(event):
            args = event.get_command_args()
            platform = event.get_platform()
            user_id = event.get_user_id()
            nickname = event.get_user_nickname() or "用户"

            existing = self._get_account(platform, user_id)
            if existing:
                user = self._get_user(existing["aid"])
                name = user.get("name", "未知") if user else "未知"
                await event.reply(
                    f"你已绑定身份\n"
                    f"名称: {name}\n"
                    f"AID: {existing['aid']}\n\n"
                    f"如需解绑，请使用 /bind.unbind"
                )
                return

            if args:
                code = args[0].strip()
                await self._handle_bind_with_code(event, code, platform, user_id, nickname)
            else:
                await self._handle_bind_create(event, platform, user_id, nickname)

        @command("bind.info", help="查看绑定信息")
        async def cmd_bind_info(event):
            platform = event.get_platform()
            user_id = event.get_user_id()

            account = self._get_account(platform, user_id)
            if not account:
                await event.reply("你尚未绑定任何身份，请使用 /bind 创建或绑定")
                return

            user = self._get_user(account["aid"])
            if not user:
                await event.reply("身份数据异常，请联系管理员")
                return

            accounts = self._get_accounts_by_aid(account["aid"])
            total = len(accounts)

            lines = [
                f"── 绑定信息 ──",
                f"名称: {user.get('name', '未知')}",
                f"AID: {user['aid'][:8]}...",
                f"绑定账号数: {total}",
                f"",
                f"已绑定平台:",
            ]
            for acc in accounts:
                force_mark = " [强制替换]" if acc.get("force") else ""
                cur = " ← 当前" if acc["platform"] == platform and acc["user_id"] == user_id else ""
                lines.append(
                    f"  • {acc['platform']}/{acc['user_id']} "
                    f"({acc.get('name', '未知')}){force_mark}{cur}"
                )

            if user.get("extra"):
                lines.append("")
                lines.append("扩展字段:")
                for k, v in user["extra"].items():
                    lines.append(f"  {k}: {v}")

            await event.reply("\n".join(lines))

        @command("bind.accounts", help="列出所有绑定账号")
        async def cmd_bind_accounts(event):
            platform = event.get_platform()
            user_id = event.get_user_id()

            account = self._get_account(platform, user_id)
            if not account:
                await event.reply("你尚未绑定任何身份")
                return

            accounts = self._get_accounts_by_aid(account["aid"])

            lines = [f"── 绑定账号列表 ({len(accounts)}个) ──"]
            for i, acc in enumerate(accounts, 1):
                force_status = "开" if acc.get("force") else "关"
                display = f"{acc.get('display_platform', acc['platform'])}/{acc.get('display_user_id', acc['user_id'])}"
                lines.append(
                    f"{i}. {acc['platform']}/{acc['user_id']}\n"
                    f"   昵称: {acc.get('name', '未知')}\n"
                    f"   显示身份: {display}\n"
                    f"   强制替换: {force_status}"
                )

            await event.reply("\n".join(lines))

        @command("bind.set", help="设置扩展字段")
        async def cmd_bind_set(event):
            args = event.get_command_args()
            if len(args) < 2:
                await event.reply("用法: /bind.set <key> <value>")
                return

            key = args[0].strip()
            value = " ".join(args[1:]).strip()
            platform = event.get_platform()
            user_id = event.get_user_id()

            account = self._get_account(platform, user_id)
            if not account:
                await event.reply("你尚未绑定任何身份，请先使用 /bind")
                return

            user = self._get_user(account["aid"])
            if not user:
                await event.reply("身份数据异常")
                return

            extra = user.get("extra", {})
            extra[key] = value

            self.storage.Table("unibind_users") \
                .Update({"extra": json.dumps(extra, ensure_ascii=False)}) \
                .Where("aid = ?", account["aid"]) \
                .Execute()

            if key == "name":
                self.storage.Table("unibind_users") \
                    .Update({"name": value}) \
                    .Where("aid = ?", account["aid"]) \
                    .Execute()

            await event.reply(f"已设置 {key} = {value}")

        @command("bind.force", help="切换强制替换")
        async def cmd_bind_force(event):
            platform = event.get_platform()
            user_id = event.get_user_id()

            account = self._get_account(platform, user_id)
            if not account:
                await event.reply("你尚未绑定任何身份，请先使用 /bind")
                return

            accounts = self._get_accounts_by_aid(account["aid"])
            if len(accounts) < 2:
                current_force = bool(account.get("force"))
                if current_force:
                    self.storage.Table("unibind_accounts") \
                        .Update({"force": 0}) \
                        .Where("platform = ? AND user_id = ?", platform, user_id) \
                        .Execute()
                    await event.reply("已关闭强制替换")
                else:
                    self.storage.Table("unibind_accounts") \
                        .Update({
                            "force": 1,
                            "display_platform": platform,
                            "display_user_id": user_id,
                        }) \
                        .Where("platform = ? AND user_id = ?", platform, user_id) \
                        .Execute()
                    await event.reply(
                        f"已开启强制替换\n"
                        f"显示身份: {platform}/{user_id}"
                    )
                return

            current_force = bool(account.get("force"))
            if current_force:
                self.storage.Table("unibind_accounts") \
                    .Update({"force": 0}) \
                    .Where("platform = ? AND user_id = ?", platform, user_id) \
                    .Execute()
                await event.reply("已关闭强制替换")
                return

            lines = ["请选择替换后的显示身份:"]
            for i, acc in enumerate(accounts, 1):
                cur = " ← 当前" if acc["platform"] == platform and acc["user_id"] == user_id else ""
                lines.append(f"{i}. {acc['platform']}/{acc['user_id']} ({acc.get('name', '未知')}){cur}")
            lines.append(f"{len(accounts) + 1}. 自定义输入")
            lines.append("")
            lines.append("请回复选项编号:")

            await event.reply("\n".join(lines))

            reply = await event.wait_reply(timeout=60)
            if not reply:
                await event.reply("等待超时，操作已取消")
                return

            text = reply.get_text().strip()

            try:
                choice = int(text)
                if choice < 1 or choice > len(accounts) + 1:
                    await event.reply("无效选项")
                    return
            except ValueError:
                await event.reply("请输入有效的编号")
                return

            if choice == len(accounts) + 1:
                await event.reply(
                    "请输入显示身份，格式: 平台 用户ID\n"
                    "例如: yunhu U1001"
                )
                custom_reply = await event.wait_reply(timeout=60)
                if not custom_reply:
                    await event.reply("等待超时，操作已取消")
                    return

                parts = custom_reply.get_text().strip().split()
                if len(parts) < 2:
                    await event.reply("格式错误，需要: 平台 用户ID")
                    return

                display_platform = parts[0]
                display_user_id = parts[1]
            else:
                selected = accounts[choice - 1]
                display_platform = selected["platform"]
                display_user_id = selected["user_id"]

            with self.storage.transaction():
                self.storage.Table("unibind_accounts") \
                    .Update({
                        "force": 1,
                        "display_platform": display_platform,
                        "display_user_id": display_user_id,
                    }) \
                    .Where("platform = ? AND user_id = ?", platform, user_id) \
                    .Execute()

            await event.reply(
                f"已开启强制替换\n"
                f"显示身份: {display_platform}/{display_user_id}\n\n"
                f"其他模块将看到你以 {display_platform}/{display_user_id} 的身份活动"
            )

        @command("bind.unbind", help="解绑当前账号")
        async def cmd_bind_unbind(event):
            platform = event.get_platform()
            user_id = event.get_user_id()

            account = self._get_account(platform, user_id)
            if not account:
                await event.reply("你尚未绑定任何身份")
                return

            confirmed = await event.confirm(
                f"确定要解绑 {platform}/{user_id} 吗？"
            )
            if not confirmed:
                await event.reply("已取消解绑")
                return

            aid = account["aid"]
            remaining = self._count_accounts(aid)

            with self.storage.transaction():
                self.storage.Table("unibind_accounts") \
                    .Delete() \
                    .Where("platform = ? AND user_id = ?", platform, user_id) \
                    .Execute()

                if remaining <= 1:
                    self.storage.Table("unibind_users") \
                        .Delete() \
                        .Where("aid = ?", aid) \
                        .Execute()

            if remaining <= 1:
                await event.reply("已解绑，身份已删除（无其他绑定账号）")
            else:
                await event.reply(f"已解绑 {platform}/{user_id}")

    async def _handle_bind_create(self, event, platform: str, user_id: str, nickname: str):
        with self.storage.transaction():
            aid = self._create_user(nickname)
            self._bind_account(aid, platform, user_id, nickname,
                               display_platform=platform, display_user_id=user_id)

        expire_seconds = self._config.get("verify_code_expire", 300)
        code = self._generate_code()
        expires_at = time.time() + expire_seconds

        self.storage.Table("unibind_verify").Insert({
            "code": code,
            "aid": aid,
            "platform": platform,
            "user_id": user_id,
            "expires_at": expires_at,
        }).Execute()

        minutes = expire_seconds // 60
        await event.reply(
            f"身份创建成功！\n\n"
            f"名称: {nickname}\n"
            f"AID: {aid[:8]}...\n"
            f"当前绑定: {platform}/{user_id}\n\n"
            f"验证码: {code}\n"
            f"有效期: {minutes}分钟\n\n"
            f"在其他平台发送 /bind {code} 即可绑定到同一身份"
        )

    async def _handle_bind_with_code(self, event, code: str, platform: str, user_id: str, nickname: str):
        now = time.time()
        verify_cols = ("code", "aid", "platform", "user_id", "expires_at")
        vrow = self.storage.Table("unibind_verify") \
            .Select(*verify_cols) \
            .Where("code = ?", code) \
            .ExecuteOne()
        verify = self._row_to_dict(vrow, verify_cols)

        if not verify:
            await event.reply("验证码无效，请检查后重试")
            return

        if verify["expires_at"] < now:
            self.storage.Table("unibind_verify").Delete().Where("code = ?", code).Execute()
            await event.reply("验证码已过期，请重新获取")
            return

        if verify["platform"] == platform and verify["user_id"] == user_id:
            await event.reply("不能绑定自己哦")
            return

        aid = verify["aid"]

        user = self._get_user(aid)
        if not user:
            self.storage.Table("unibind_verify").Delete().Where("code = ?", code).Execute()
            await event.reply("关联的身份不存在，请重新获取验证码")
            return

        accounts = self._get_accounts_by_aid(aid)

        lines = [
            f"验证通过！将绑定到身份: {user.get('name', '未知')}",
            f"",
            f"请选择此账号的显示身份:",
        ]
        for i, acc in enumerate(accounts, 1):
            lines.append(f"{i}. {acc['platform']}/{acc['user_id']} ({acc.get('name', '未知')})")
        lines.append(f"{len(accounts) + 1}. 使用当前平台身份 ({platform}/{user_id})")
        lines.append(f"{len(accounts) + 2}. 自定义输入")
        lines.append("")
        lines.append("请回复选项编号:")

        await event.reply("\n".join(lines))

        reply = await event.wait_reply(timeout=60)
        if not reply:
            await event.reply("等待超时，绑定已取消")
            return

        text = reply.get_text().strip()
        try:
            choice = int(text)
            if choice < 1 or choice > len(accounts) + 2:
                await event.reply("无效选项，绑定已取消")
                return
        except ValueError:
            await event.reply("请输入有效编号，绑定已取消")
            return

        if choice == len(accounts) + 2:
            await event.reply(
                "请输入显示身份，格式: 平台 用户ID\n"
                "例如: yunhu U1001"
            )
            custom_reply = await event.wait_reply(timeout=60)
            if not custom_reply:
                await event.reply("等待超时，绑定已取消")
                return
            parts = custom_reply.get_text().strip().split()
            if len(parts) < 2:
                await event.reply("格式错误，绑定已取消")
                return
            display_platform = parts[0]
            display_user_id = parts[1]
        elif choice == len(accounts) + 1:
            display_platform = platform
            display_user_id = user_id
        else:
            selected = accounts[choice - 1]
            display_platform = selected["platform"]
            display_user_id = selected["user_id"]

        with self.storage.transaction():
            self._bind_account(aid, platform, user_id, nickname,
                               display_platform=display_platform,
                               display_user_id=display_user_id)
            self.storage.Table("unibind_verify").Delete().Where("code = ?", code).Execute()

        await event.reply(
            f"绑定成功！\n\n"
            f"身份: {user.get('name', '未知')}\n"
            f"当前绑定: {platform}/{user_id}\n"
            f"显示身份: {display_platform}/{display_user_id}\n\n"
            f"可使用 /bind.force 开启强制替换"
        )

    _middleware_cols = ("aid", "force", "display_platform", "display_user_id")

    def _setup_middleware(self):
        @self.sdk.adapter.middleware
        async def _unibind_middleware(data: dict):
            if data.get("type") != "message":
                return data

            platform = data.get("platform", "")
            user_id = str(data.get("user_id", ""))
            if not platform or not user_id:
                return data

            row = self.storage.Table("unibind_accounts") \
                .Select(*self._middleware_cols) \
                .Where("platform = ? AND user_id = ?", platform, user_id) \
                .ExecuteOne()
            r = self._row_to_dict(row, self._middleware_cols)

            if r and r.get("force"):
                data["unibind_original"] = {
                    "platform": data.get("platform"),
                    "user_id": data.get("user_id"),
                }
                data["platform"] = r["display_platform"]
                data["user_id"] = r["display_user_id"]

                sender = data.get("sender")
                if isinstance(sender, dict):
                    sender["user_id"] = r["display_user_id"]
                    if "nickname" in sender:
                        user_info = self._get_user(r["aid"])
                        if user_info and user_info.get("name"):
                            sender["nickname"] = user_info["name"]

            return data

    # ── 对外 API ──

    def resolve(self, platform: str, user_id: str) -> Optional[str]:
        row = self.storage.Table("unibind_accounts") \
            .Select("aid") \
            .Where("platform = ? AND user_id = ?", platform, str(user_id)) \
            .ExecuteOne()
        if row:
            return row[0]
        return None

    def get_user(self, aid: str) -> Optional[Dict]:
        return self._get_user(aid)

    def get_accounts(self, aid: str) -> List[Dict]:
        return self._get_accounts_by_aid(aid)

    def get_extra(self, aid: str) -> Dict:
        user = self._get_user(aid)
        if user:
            return user.get("extra", {})
        return {}

    def resolve_batch(self, pairs: List[tuple]) -> Dict[str, Optional[str]]:
        result = {}
        for platform, user_id in pairs:
            key = f"{platform}:{user_id}"
            aid = self.resolve(platform, user_id)
            result[key] = aid
        return result

    def is_force_enabled(self, platform: str, user_id: str) -> bool:
        row = self.storage.Table("unibind_accounts") \
            .Select("force") \
            .Where("platform = ? AND user_id = ?", platform, str(user_id)) \
            .ExecuteOne()
        return bool(row and row[0])

    def get_display_identity(self, platform: str, user_id: str) -> Optional[Dict]:
        cols = ("display_platform", "display_user_id", "force")
        row = self.storage.Table("unibind_accounts") \
            .Select(*cols) \
            .Where("platform = ? AND user_id = ?", platform, str(user_id)) \
            .ExecuteOne()
        r = self._row_to_dict(row, cols)
        if r and r.get("force"):
            return {
                "platform": r["display_platform"],
                "user_id": r["display_user_id"],
            }
        return None
