"""算法模板。"""
from typing import TYPE_CHECKING

from vnpy.trader.object import TickData, OrderData, TradeData, ContractData
from vnpy.trader.constant import OrderType, Offset, Direction

from .base import AlgoStatus

if TYPE_CHECKING:
    from .engine import AlgoEngine

# AlgoTemplate 是 vnpy_algotrading（VeighNa 算法交易模块）中所有具体交易算法（如 TWAP、VWAP、冰山委托、狙击手等）的抽象基类/模板类。
# 在 VeighNa 的算法交易架构中，AlgoTemplate 位于底层引擎（AlgoEngine）与上层具体算法策略之间，主要承担以下核心职责
# 定义标准生命周期与状态机：统一管理算法的暂停（PAUSED）、运行（RUNNING）、停止（STOPPED）和结束（FINISHED）四种状态，并控制不同状态下的行为（如仅在 RUNNING 时响应行情、定时器和允许发单）。
# 封装交易与查询接口：屏蔽底层 AlgoEngine 的复杂交互，为算法开发者提供简洁的买入（buy）、卖出（sell）、撤单（cancel_order / cancel_all）、查行情（get_tick）、查合约（get_contract）等方法。
# 事件路由与数据维护：接收引擎推送的行情、委托、成交和定时器事件，自动维护活跃委托表（active_orders）、已成交数量（traded）和成交均价（traded_price），然后再分发给子类的回调方法。
# 参数与状态序列化（供 UI 和日志使用）：通过 default_setting 和 variables 约定，配合 get_data()、put_event() 和 write_log()，实现算法状态向图形界面或外部系统的实时推送。
class AlgoTemplate:
    """算法模板"""
    # 实例计数器，通常由 AlgoEngine 在创建算法实例时用于生成唯一的算法实例名称（如 TwapAlgo_1、TwapAlgo_2）
    _count: int = 0                 # 实例计数
    # 算法在 UI 界面上的显示名称（例如 "TWAP 时间加权平均"），方便用户在前端下拉列表中识别，子类通常需要重写此属性。
    display_name: str = ""          # 显示名称
    # 算法的默认参数字典（键为参数名，值为默认值）。一方面用于 UI 生成参数输入框，另一方面 get_parameters() 会遍历它的键来提取实例的当前参数值。
    default_setting: dict = {}      # 默认参数
    # 需要暴露给外部/UI 监控的动态变量名称列表。
    # get_variables() 会遍历该列表，通过 getattr 获取实例对应的实时状态值。
    variables: list = []            # 变量名称

    def __init__(
        self,
        algo_engine: "AlgoEngine",
        algo_name: str,
        vt_symbol: str,
        direction: Direction,
        offset: Offset,
        price: float,
        volume: float,
        setting: dict
    ) -> None:
        """构造函数"""
        # AlgoEngine 只在 TYPE_CHECKING 下导入，运行时去掉引号会 NameError。
        # 指向所属 AlgoEngine 引擎对象的引用。算法发单、撤单、查数据、推事件、写日志都需要通过它来完成。（使用字符串引号是为了配合 TYPE_CHECKING 避免循环导入报错。）
        self.algo_engine: "AlgoEngine" = algo_engine  # noqa: UP037
        self.algo_name: str = algo_name
        # 目标交易合约的 VeighNa 标准代码（格式通常为 合约代码.交易所，如 rb2501.SHFE）
        self.vt_symbol: str = vt_symbol
        # 算法任务的总体交易方向（Direction.LONG 多头 / Direction.SHORT 空头）。
        self.direction: Direction = direction
        # 算法任务的开平方向（如 Offset.OPEN 开仓、Offset.CLOSE 平仓等；股票等无开平概念的市场通常为 Offset.NONE）。
        self.offset: Offset = offset
        # 算法任务的目标价格或限制价格（具体含义由子类算法决定，如限价基准或保护价）。
        self.price: float = price
        # 算法任务的总目标委托数量
        self.volume: float = volume
        # 算法当前的运行状态。初始值为 AlgoStatus.PAUSED（暂停状态），需要调用 start() 后才会进入 RUNNING。
        self.status: AlgoStatus = AlgoStatus.PAUSED
        # 算法当前累计已成交的总数量，初始为 0，在 update_trade 中自动累加。
        self.traded: float = 0
        # 算法当前累计成交的加权平均成交价，初始为 0，在 update_trade 中自动重新计算。
        self.traded_price: float = 0
        # 活跃委托字典，键为 vt_orderid，值为对应的 OrderData 对象。用于实时跟踪当前仍在挂单中（未全部成交且未撤销）的子订单，方便 cancel_all() 一键全撤。
        self.active_orders: dict[str, OrderData] = {}  # vt_orderid:order
    # 接收最新行情快照。仅当 self.status == AlgoStatus.RUNNING 时，才会调用 self.on_tick(tick) 将行情传递给子类。
    def update_tick(self, tick: TickData) -> None:
        """行情数据更新"""
        if self.status == AlgoStatus.RUNNING:
            self.on_tick(tick)
    # 接收委托状态回报。首先维护活跃委托字典：如果 order.is_active() 为真，则存入/更新 self.active_orders；否则（已全成/已撤销/拒单），
    # 如果它在字典中则将其移除（pop）。无论当前算法处于什么状态，最后都会调用 self.on_order(order) 通知子类（确保撤单/暂停期间仍能正确处理委托回报）。
    def update_order(self, order: OrderData) -> None:
        """委托数据更新"""
        if order.is_active():
            self.active_orders[order.vt_orderid] = order
        elif order.vt_orderid in self.active_orders:
            self.active_orders.pop(order.vt_orderid)

        self.on_order(order)

    # 接收成交回报。按加权平均公式自动计算并更新 self.traded（累计成交量）和 self.traded_price（成交均价）：总金额 = 原均价 × 原成交量 + 本次成交价 × 本次成交量，
    # 再除以新的累计成交量。最后无论状态如何，都会调用 self.on_trade(trade)。
    def update_trade(self, trade: TradeData) -> None:
        """成交数据更新"""
        cost: float = self.traded_price * self.traded + trade.price * trade.volume
        self.traded += trade.volume
        self.traded_price = cost / self.traded

        self.on_trade(trade)
    # 接收引擎每秒触发一次的定时信号。仅当 self.status == AlgoStatus.RUNNING 时，才会调用 self.on_timer()。
    def update_timer(self) -> None:
        """每秒定时更新"""
        if self.status == AlgoStatus.RUNNING:
            self.on_timer()

    def on_tick(self, tick: TickData) -> None:
        """行情回调"""
        return

    def on_order(self, order: OrderData) -> None:
        """委托回调"""
        return

    def on_trade(self, trade: TradeData) -> None:
        """成交回调"""
        return

    def on_timer(self) -> None:
        """定时回调"""
        return

    def start(self) -> None:
        """启动"""
        self.status = AlgoStatus.RUNNING
        self.put_event()

        self.write_log("算法启动")

    def stop(self) -> None:
        """停止"""
        self.status = AlgoStatus.STOPPED
        self.cancel_all()
        self.put_event()

        self.write_log("算法停止")

    def finish(self) -> None:
        """结束"""
        self.status = AlgoStatus.FINISHED
        self.cancel_all()
        self.put_event()

        self.write_log("算法结束")

    def pause(self) -> None:
        """暂停"""
        self.status = AlgoStatus.PAUSED
        self.put_event()

        self.write_log("算法暂停")

    def resume(self) -> None:
        """恢复"""
        self.status = AlgoStatus.RUNNING
        self.put_event()

        self.write_log("算法恢复")

    def buy(
        self,
        price: float,
        volume: float,
        order_type: OrderType = OrderType.LIMIT,
        offset: Offset = Offset.NONE
    ) -> str:
        """买入"""
        if self.status != AlgoStatus.RUNNING:
            return ""

        msg: str = f"{self.vt_symbol}，委托买入{order_type.value}，{volume}@{price}"
        self.write_log(msg)

        vt_orderid: str = self.algo_engine.send_order(
            self,
            Direction.LONG,
            price,
            volume,
            order_type,
            offset
        )

        return vt_orderid

    def sell(
        self,
        price: float,
        volume: float,
        order_type: OrderType = OrderType.LIMIT,
        offset: Offset = Offset.NONE
    ) -> str:
        """卖出"""
        if self.status != AlgoStatus.RUNNING:
            return ""

        msg: str = f"{self.vt_symbol}委托卖出{order_type.value}，{volume}@{price}"
        self.write_log(msg)

        vt_orderid: str = self.algo_engine.send_order(
            self,
            Direction.SHORT,
            price,
            volume,
            order_type,
            offset
        )

        return vt_orderid

    def cancel_order(self, vt_orderid: str) -> None:
        """撤销委托"""
        self.algo_engine.cancel_order(self, vt_orderid)

    def cancel_all(self) -> None:
        """全撤委托"""
        if not self.active_orders:
            return

        vt_orderid: str
        for vt_orderid in self.active_orders.keys():
            self.cancel_order(vt_orderid)

    def get_tick(self) -> TickData | None:
        """查询行情"""
        return self.algo_engine.get_tick(self)

    def get_contract(self) -> ContractData | None:
        """查询合约"""
        return self.algo_engine.get_contract(self)

    def get_parameters(self) -> dict:
        """获取算法参数"""
        strategy_parameters: dict = {}
        name: str
        for name in self.default_setting.keys():
            strategy_parameters[name] = getattr(self, name)
        return strategy_parameters

    def get_variables(self) -> dict:
        """获取算法变量"""
        strategy_variables: dict = {}
        name: str
        for name in self.variables:
            strategy_variables[name] = getattr(self, name)
        return strategy_variables

    def get_data(self) -> dict:
        """获取算法信息"""
        algo_data: dict = {
            "algo_name": self.algo_name,
            "vt_symbol": self.vt_symbol,
            "direction": self.direction,
            "offset": self.offset,
            "price": self.price,
            "volume": self.volume,
            "status": self.status,
            "traded": self.traded,
            "left": self.volume - self.traded,
            "traded_price": self.traded_price,
            "parameters": self.get_parameters(),
            "variables": self.get_variables()
        }
        return algo_data

    def write_log(self, msg: str) -> None:
        """输出日志"""
        self.algo_engine.write_log(msg, self)

    def put_event(self) -> None:
        """推送更新"""
        data: dict = self.get_data()
        self.algo_engine.put_algo_event(self, data)
