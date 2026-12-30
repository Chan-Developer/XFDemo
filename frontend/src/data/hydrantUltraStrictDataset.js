// 知识图谱只使用分组计数，样例及内部元数据由管理员接口返回。
export const ultraStrictDataset = {
  "scopeDistribution": [
    {
      "label": "内部组件",
      "value": 763
    },
    {
      "label": "箱体外观",
      "value": 712
    }
  ],
  "defectGroups": [
    {
      "name": "箱体外观",
      "total": 943,
      "items": [
        {
          "label": "室内消火栓箱体或箱门被物品遮挡",
          "value": 337
        },
        {
          "label": "室内消火栓箱明显部位未采用耐久性文字或图形标注操作说明",
          "value": 288
        },
        {
          "label": "室内消火栓箱门上未标注“消火栓”和英文“FIRE HYDRANT”字样",
          "value": 256
        },
        {
          "label": "室内消火栓箱体无铭牌",
          "value": 25
        },
        {
          "label": "室内消火栓箱门缺失",
          "value": 16
        },
        {
          "label": "室内消火栓无箱体",
          "value": 11
        },
        {
          "label": "室内消火栓箱门标识模糊",
          "value": 6
        },
        {
          "label": "室内消火栓箱锈蚀",
          "value": 4
        }
      ]
    },
    {
      "name": "内部组件",
      "total": 648,
      "items": [
        {
          "label": "室内消火栓手轮缺失",
          "value": 174
        },
        {
          "label": "消防软管卷盘供水管道折弯严重",
          "value": 170
        },
        {
          "label": "室内消火栓栓口方向错误",
          "value": 127
        },
        {
          "label": "室内消火栓消防接口缺失",
          "value": 69
        },
        {
          "label": "室内消火栓无消防水枪",
          "value": 68
        },
        {
          "label": "室内消火栓无消防水带",
          "value": 40
        }
      ]
    },
    {
      "name": "合规样本",
      "total": 194,
      "items": [
        {
          "label": "合规样本",
          "value": 194
        }
      ]
    }
  ]
}

export const formatPercent = (value, total) => {
  if (!total) return '0%'
  return `${((value / total) * 100).toFixed(1)}%`
}
