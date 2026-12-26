# 消防智检：检测链路与版本基线

## 2026-12-26 优化前快照

| 代码 | 用途 | 变更 |
| --- | --- | --- |
| `8b9d3bb` V8 | 公网检测逻辑 | 归档后端与现用前端、自检脚本组合。报告不展示组件列表，API 与历史标注仍保留组件框。 |
| `2292b44` V9 | 服务器工作目录 | 供水阀位、控制柜挡位和灯组分别取证，改进泵房主体选择。 |
| `aecde37` V10 M1–M3 | 开发回归 | M1 严格按目标隐患比对，M2 聚焦同一设备，M3 对报警阀、选择器、灭火器表盘定向读数。 |

这是源码基线，不是服务器镜像。公网进程与磁盘源码版本曾不同；部署前核对健康接口中的发布标记和新请求的 trace.version。密钥、权重、原图、历史记录和测试集不入库。

## 一张图片如何变成报告

```mermaid
flowchart TD
  A[浏览器 Vue 智能检测] --> B[阿里云 Nginx 转发 API]
  B --> C[Flask 认证与依赖预检]
  C -->|缺少依赖| E[服务错误 不生成结论]
  C --> D[模型 1 统一 YOLO 64 类组件]
  D --> F[原图 + 候选框 + 局部图]
  F --> G[视觉模型确认主体和范围]
  G -->|身份冲突| R[二次辨别]
  R -->|仍不清楚| U[无法判断]
  R -->|确认| H{分支}
  G -->|确认| H
  G -->|证据不足| U
  H -->|室内消火栓、室外消火栓、灭火器| I[模型 2 初检草稿]
  H -->|其余八类| J[按设施检索检查项]
  I --> J
  J --> K[模型 3 独立原图核验]
  K --> L[逐条绑定位置、事实和状态]
  L --> M[按需补核和专项读数]
  M --> N[规则裁定和报告排版]
  U --> O[检测历史与人工修订]
  N --> O
```

- 三个角色不等于三套权重。当前本地模式下，模型 2 和 3 共用一个 SGLang Qwen3-VL-32B 服务；主体确认使用复核角色。心跳检查服务可用性，不等于每一步完成推理。
- 64 是统一检测器的组件类别数，不是 64 种设施或隐患。统一模式每次调用一个检测器；双视图打开时原图和镜像分别推理再合并。框是线索，空框不代表缺失。送给视觉模型的不是带标签的截图。
- V10 每张图确定一个主分支。原三类以外另有：水泵接合器、消防供水设施、湿式报警阀组、洒水喷头、火灾探测器、火灾报警控制器、疏散通道、防火门。供水先查可见部位再出题；闭门消火栓查外观，开门查内部。
- 检查知识来自版本化代码规则，不是在线法规检索。最终核验独立看图，不把草稿当证据。检查项状态为支持异常、排除异常、不确定或不适用。缺失要有完整可见区域，读数要清晰。局部正常不等于整机通过。
- 检测接口按阶段推送 NDJSON，完成后写入历史；人工修订保留原始结果。登录账户依赖数据库，检测记录和图片另存于运行目录。型材计数走独立服务。

## 从哪里改

| 职责 | 入口 |
| --- | --- |
| 网关、界面、心跳 | `deploy/nginx.conf`、`frontend/src/views/InspectView.vue`、`backend/api/routes/inspection.py` |
| 编排、可用性 | `backend/modules/inspection/pipeline.py`、`availability.py` |
| 定位、分类 | `backend/infrastructure/vision/yolo_detector.py`、`scripts/yolo_infer.py`、`router.py`、`intent.py` |
| 检查清单、专项 | `check_plan.py`、`facility_checks.py`、`water_supply.py`、`supply_states.py`、`detail_reads.py` |
| 证据和输出 | `evidence_gate.py`、`focused_review.py`、`screening.py`、`evidence_summary.py` |
| 留痕与修订 | `backend/modules/history/`、`runtime/history/inspection/` |
| 启停和检查 | `scripts/backend/` 下的 `start_local_vlm.py`、`start_backend.sh`、`stop_backend.sh`、`check_backend.sh` |

## 回归基线

15 张历史错例，V9 用归档输出，V10 用本地推理。指定隐患两版均 3/8，正常图告警均 3/8，供水状态从 4/6 到 5/6；V10 耗时中位数 103.2 秒。状态读对不等于报告正确。未覆盖的隐患也要进入分母。结果仅用于开发排错，不能外推为准确率。67 张独立集不用于开发、阈值选择或本次回归。

```bash
python -m pytest -q tests
python scripts/backend/compare_inspection.py --help
```
