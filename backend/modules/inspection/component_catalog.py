"""统一检测器的组件顺序。运行时只用全路径匹配，不拿类别序号猜测旧权重的含义。"""
from typing import NamedTuple


class Component(NamedTuple):
    name: str
    branch: str
    title: str
    area: str
    defects: str

    @property
    def question(self):
        return f"核对{self.area}有无{self.defects.replace('|','或')}。"


# 专项负责状态/缺失；这里限定单个零件额外可核验的外观，不推断功能和合规。
COMPONENTS = (
    Component("室内消火栓/室内消火栓", "indoor_hydrant", "栓体", "栓体与箱壁连接", "断裂|脱落"),
    Component("室内消火栓/操作说明", "indoor_hydrant", "操作说明", "说明图文字与边角", "撕裂|剥落"),
    Component("室内消火栓/消火栓手轮", "indoor_hydrant", "手轮", "轮缘与轮辐", "断裂|破损"),
    Component("室内消火栓/消火栓按钮", "indoor_hydrant", "消火栓按钮", "按钮面盖和固定座", "破裂|脱落"),
    Component("室内消火栓/消火栓按钮信号线路", "indoor_hydrant", "按钮信号线路", "按钮出线口与线皮", "断裂|破皮"),
    Component("室内消火栓/消火栓文字标志", "indoor_hydrant", "消火栓文字标志", "标志字面", "脱落|剥落"),
    Component("室内消火栓/消火栓箱体", "indoor_hydrant", "箱体", "箱壁及箱底", "穿孔|破裂|变形|凹陷"),
    Component("室内消火栓/消火栓箱门", "indoor_hydrant", "箱门", "门扇及铰接处", "断裂|脱落|变形|破损"),
    Component("室内消火栓/消防接口", "indoor_hydrant", "消防接口", "接口端面及接扣", "开裂|断裂"),
    Component("室内消火栓/消防水带", "indoor_hydrant", "水带", "带身及接扣", "破洞|撕裂"),
    Component("室内消火栓/消防水枪", "indoor_hydrant", "水枪", "枪身及枪口", "破裂|断裂"),
    Component("室内消火栓/消防软管卷盘", "indoor_hydrant", "卷盘", "卷盘边缘及支架", "断裂|脱落"),
    Component("室内消火栓/消防软管卷盘/软管", "indoor_hydrant", "软管", "软管表层和接头", "开裂|脱落"),
    Component("室外消火栓/启闭阀杆", "outdoor_hydrant", "启闭阀杆", "阀杆外露段", "折断|断裂"),
    Component("室外消火栓/排放余水装置", "outdoor_hydrant", "排放余水装置", "排放口连接处", "开裂|断裂"),
    Component("室外消火栓/消火栓栓体", "outdoor_hydrant", "室外栓体", "栓身和底座", "开裂|穿孔"),
    Component("室外消火栓/消防接口", "outdoor_hydrant", "消防接口", "出水口与接扣", "开裂|断裂"),
    Component("消防供水设施/水泵控制柜/手动自动状态转换开关", "water_supply", "手自动转换开关", "选择旋钮和指针实体", "断裂|脱落"),
    Component("消防供水设施/消防给水管道", "water_supply", "给水管道", "管壁及接缝", "开裂|穿孔"),
    Component("消防供水设施/管网蝶阀", "water_supply", "蝶阀", "操作柄与转轴连接", "断裂|脱落"),
    Component("消防供配电/消防设备控制柜", "water_supply", "消防设备控制柜", "柜门及面板", "破裂|脱落"),
    Component("消防应急照明和疏散指示系统/出口标志灯具", "emergency_lighting", "出口标志灯", "灯面及出口图案", "破碎|脱落"),
    Component("消防应急照明和疏散指示系统/方向标志灯具", "emergency_lighting", "方向标志灯", "灯面及方向箭头", "破碎|脱落"),
    Component("消防应急照明和疏散指示系统/消防应急照明灯具", "emergency_lighting", "应急照明灯", "灯头与固定座", "断裂|脱落"),
    Component("消防水泵接合器/多用式消防水泵接合器手轮", "water_pump_connector", "接合器手轮", "手轮及轮辐", "断裂|破损"),
    Component("消防水泵接合器/本体", "water_pump_connector", "接合器本体", "接合器壳体和底座", "开裂|穿孔"),
    Component("消防水泵接合器/消防接口", "water_pump_connector", "消防接口", "接合器接口端面", "断裂|开裂"),
    Component("消防水泵接合器/铭牌", "water_pump_connector", "铭牌", "铭牌面板和固定点", "断裂|脱落"),
    Component("湿式自动喷水灭火系统/洒水喷头/下垂型喷头", "sprinkler", "下垂型喷头", "下垂型喷头支架与溅水盘", "断裂|变形"),
    Component("湿式自动喷水灭火系统/洒水喷头/直立型喷头", "sprinkler", "直立型喷头", "直立型喷头支架与溅水盘", "断裂|变形"),
    Component("湿式自动喷水灭火系统/湿式报警阀组", "wet_alarm_valve", "湿式报警阀组", "阀组连接件", "断裂|脱落"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/出水口控制阀", "wet_alarm_valve", "出水口控制阀", "出水侧操作件", "断裂|脱落"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/压力开关", "wet_alarm_valve", "压力开关", "压力开关壳体与引线口", "破裂|脱落"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/压力表", "wet_alarm_valve", "压力表", "表盘玻璃及表针", "破碎|断裂"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/延迟器", "wet_alarm_valve", "延迟器", "延迟器筒体及接头", "开裂|穿孔"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/报警管路", "wet_alarm_valve", "报警管路", "报警支管管壁及接头", "开裂|断裂"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/报警管路控制阀", "wet_alarm_valve", "报警管路控制阀", "阀柄与阀轴连接", "断裂|脱落"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/水力警铃", "wet_alarm_valve", "水力警铃", "铃罩与固定件", "破裂|脱落"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/湿式报警阀", "wet_alarm_valve", "湿式报警阀", "阀体及阀盖", "开裂|穿孔"),
    Component("湿式自动喷水灭火系统/湿式报警阀组/进水口控制阀", "wet_alarm_valve", "进水口控制阀", "进水侧操作件", "断裂|脱落"),
    Component("湿式自动喷水灭火系统/配水管道", "sprinkler_pipe", "配水管道", "配水管壁与接头", "开裂|穿孔"),
    Component("火灾自动报警系统/图形显示装置", "alarm_auxiliary", "图形显示装置", "图形显示屏与面框", "破裂|脱落"),
    Component("火灾自动报警系统/消防专用电话总机", "alarm_auxiliary", "消防专用电话总机", "话柄及连接线", "断裂|破损"),
    Component("火灾自动报警系统/消防应急广播主机", "alarm_auxiliary", "消防应急广播主机", "广播面板及话筒连接", "断裂|脱落"),
    Component("火灾自动报警系统/火灾报警控制器", "fire_alarm_controller", "火灾报警控制器", "主机壳体和前面板", "开裂|脱落"),
    Component("火灾自动报警系统/火灾报警控制器/报警控制器打印装置", "fire_alarm_controller", "打印装置", "打印机盖及出纸口", "破裂|脱落"),
    Component("火灾自动报警系统/火灾报警控制器/报警控制器指示灯", "fire_alarm_controller", "指示灯", "指示灯灯罩和标识", "破裂|脱落"),
    Component("火灾自动报警系统/火灾报警控制器/报警控制器按键", "fire_alarm_controller", "按键", "按键帽及固定面板", "破裂|脱落"),
    Component("火灾自动报警系统/火灾报警控制器/报警控制器显示器", "fire_alarm_controller", "显示器", "液晶屏及边框", "破裂|脱落"),
    Component("火灾自动报警系统/火灾报警控制器/消防联动控制盘", "fire_alarm_controller", "消防联动控制盘", "联动盘按键与面板", "破裂|脱落"),
    Component("火灾自动报警系统/火灾自动报警系统线路", "alarm_auxiliary", "火灾报警线路", "可见接线及护套", "断裂|破皮"),
    Component("火灾自动报警系统/点型火灾探测器", "fire_detector", "点型火灾探测器", "探测器外壳与格栅", "破裂|脱落"),
    Component("灭火器/保险装置", "fire_extinguisher", "保险装置", "保险销销杆与拉环", "折断|断裂"),
    Component("灭火器/压力指示器", "fire_extinguisher", "压力指示器", "表盖和表针实体", "破碎|断裂"),
    Component("灭火器/喷嘴", "fire_extinguisher", "喷嘴", "喷嘴口及管端", "开裂|断裂"),
    Component("灭火器/喷管", "fire_extinguisher", "喷管", "喷管外皮及连接处", "开裂|脱落"),
    Component("灭火器/推车式灭火器操作机构", "fire_extinguisher", "推车式灭火器操作机构", "操作杆和连接件", "断裂|脱落"),
    Component("灭火器/推车式灭火器车架", "fire_extinguisher", "推车式灭火器车架", "车架及轮轴", "断裂|脱落"),
    Component("灭火器/提压把", "fire_extinguisher", "提压把", "压把和铰接点", "断裂|脱落"),
    Component("灭火器/瓶体", "fire_extinguisher", "瓶体", "筒体及瓶底", "穿孔|凹陷"),
    Component("防火门/常闭式防火门闭门器", "fire_door", "闭门器", "连杆及两端固定座", "断裂|脱落"),
    Component("防火门/门扇", "fire_door", "门扇", "门扇板面和连接边", "破洞|断裂"),
    Component("防火门/门框", "fire_door", "门框", "门框固定边及接缝", "开裂|脱落"),
    Component("防火门/顺序器", "fire_door", "顺序器", "顺序器摆臂及固定端", "断裂|脱落"),
)
BY_NAME = {item.name: item for item in COMPONENTS}
# 决定是否分配独立局部视图，不是异常判定阈值。
REVIEW_MIN = .35
AUXILIARY = {"alarm_auxiliary": "报警系统附件", "sprinkler_pipe": "配水管道"}
