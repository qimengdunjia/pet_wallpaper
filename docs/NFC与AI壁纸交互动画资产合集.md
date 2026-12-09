<!-- 文件用途：收录触控、待机和 NFC 互动动画的制作规格、动作定义及参考图入口。 -->

# NFC 与 AI 壁纸交互动画资产合集

来源为 [iChery 云文档《NFC与AI壁纸交互动画资产合集》][source]。参考图链接可定位至原文对应的图片，访问沿用云文档权限。

## 触控交互动画

### 加载过场动画

- 成片共 10 秒，含 3 秒先导动画和 7 秒等待循环动画。分辨率 1080p，帧率 24 fps，画面比例 16:9。
- 动画主体为猫、狗。限制用户上传 1 张宠物正面清晰照片。
- 简洁的半写实绿地占画面三分之一，蓝天白云占三分之二。
- 先导段中，一只猫和一只狗先后跑入画面中央，进入持续奔跑状态。
- 等待段中，猫狗保持在画面中央。开头猫在前、狗紧跟在后，随后狗超过猫，最后猫再超过狗，回到初始前后位置，使循环段首尾帧一致。
- 动作固定。先导段只播放一次，随后循环播放等待段，直至加载完成。[加载过场参考图][touch-loading]

### 交互壁纸动画

- 每段 4 秒，1080p、24 fps、16:9。动作固定，首尾帧一致。
- 猫咪和狗狗使用各自对应的宠物照片。限制用户上传 1 张宠物正面清晰照片。
- 使用模板默认背景，画面从左到右分为三个等份区域。宠物正面居中趴卧，身体占画面 60%。

| 动画 | 动作定义 | 参考图 |
| --- | --- | --- |
| 猫咪待机动画 | 正面趴卧，看向画面前方。 | [猫咪待机][touch-cat-idle] |
| 猫咪伸爪至中热区 | 伸出自身左爪，用肉垫触摸正前方热区中心点，收回左爪后保持趴卧。 | [猫咪中热区][touch-cat-center] |
| 猫咪伸爪至右热区 | 伸出自身左爪，用肉垫触摸自身左前方热区中心点。随后收回右爪，保持趴卧。 | [猫咪右热区][touch-cat-right] |
| 猫咪伸爪至左热区 | 伸出自身右爪，用肉垫触摸自身右前方热区中心点。随后收回左爪，保持趴卧。 | [猫咪左热区][touch-cat-left] |
| 狗狗待机动画 | 正面趴卧，看向画面前方。 | [狗狗待机][touch-dog-idle] |
| 狗狗伸爪至中热区 | 迅速抬头，微微吐舌并摇尾巴表示兴奋。向正前方快速探头，用鼻尖轻微向上顶击热区中心点，随后收回头部，保持趴卧。 | [狗狗中热区][touch-dog-center] |
| 狗狗伸爪至右热区 | 迅速抬头，微微吐舌并摇尾巴表示兴奋。收起嘴巴后向自身左前方快速探头，用鼻尖轻微向上顶击热区中心点，随后收回头部，保持趴卧。 | [狗狗右热区][touch-dog-right] |
| 狗狗伸爪至左热区 | 迅速抬头，微微吐舌并摇尾巴表示兴奋。向自身右前方快速探头，用鼻尖轻微向上顶击热区中心点，随后收回头部，保持趴卧。 | [狗狗左热区][touch-dog-left] |

猫咪左右热区保留了原文的伸爪和收爪方向，两处收回哪只爪子待确认。狗狗三条热区动画保留原表的「伸爪」名称，动作按原表定义为鼻尖顶击。

### 待机壁纸动画

每段 4 秒，1080p、24 fps、16:9。限制用户上传 1 张对应宠物的正面清晰照片。使用模板默认背景，宠物正面居中趴卧，身体占画面 60%。

| 动画 | 动作定义 |
| --- | --- |
| 待机壁纸动画-狗 | 正脸朝前，连续嗅闻两次，随后咧嘴笑并轻微吐舌。 |
| 待机壁纸动画-猫 | 正脸朝前，随后抬起右爪，舔舐右爪毛发。 |

## NFC 互动动画

主体均为猫咪，限制用户上传 1 张宠物正面清晰照片。每段输出为 1080p、24 fps、16:9。表中「—」表示原文未指定声音要求。

| 模板 | 时长 | 动作定义 | 声音要求 | 结束状态 | 图片示例 |
| --- | --- | --- | --- | --- | --- |
| NFC-01 戳一戳 | 4 秒 | 从趴卧待机开始，猫咪缓慢眯眼，面部放松，伴随轻微的头部变化和呼吸起伏。保留原文所指第二张图的「眯眼、呼噜」反馈，避免突然抬头或翻滚。 | 轻柔呼噜声，与眯眼及放松阶段同步。 | 睁眼，恢复原趴卧姿态。 | [戳一戳][nfc-01] |
| NFC-02 摸肚子 | 6 秒 | 猫咪先侧转身体，再翻身露出肚皮，四肢自然放松，呈四仰八叉姿态。短暂停留后自然翻回。 | — | 翻回并恢复原趴卧姿态。 | [摸肚子][nfc-02] |
| NFC-03 舔左前爪 | 4 秒 | 抬起自身左前爪，头部靠近，舔舐爪背 2～3 次。右前爪自然支撑身体，舔完后放下左前爪。 | 轻微舔舐声，与舌头动作同步。 | 左前爪归位，恢复原趴卧姿态。 | [舔左前爪][nfc-03] |
| NFC-04 舔右前爪 | 4 秒 | 抬起自身右前爪，头部靠近，舔舐爪背 2～3 次。左前爪自然支撑身体，舔完后放下右前爪。 | 轻微舔舐声，与舌头动作同步。 | 右前爪归位，恢复原趴卧姿态。 | [舔右前爪][nfc-04] |
| NFC-05 扔毛线球 | 8 秒 | 毛线球从画面前景沿抛物线进入场景。猫咪注意到小球，起身追逐并扑球，随后回到原位置趴下。毛线球在结束前自然退出或被场景遮挡。 | 毛线球落地声、轻微跑动及扑球声。 | 回到原位置并恢复趴卧，场景无残留道具。 | [扔毛线球][nfc-05] |
| NFC-06 逗猫 | 5 秒 | 虚拟逗猫棒出现在画面前方，按预设轨迹左右移动。猫咪先用目光和头部跟随，再交替伸出前爪扑抓，身体随之左右摆动。逗猫棒退出后，猫咪收回前爪。 | — | 道具退出，恢复原趴卧姿态。 | [逗猫][nfc-06] |

[source]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac
[touch-loading]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#QEeWdw4zWor6S0xLHTCc4u5znTq
[touch-cat-idle]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#Rf5MdQ41WoE3e4x7L0rczDlLnBd
[touch-cat-center]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#LllKdF8OporfRFxg6sxcmmJtnHg
[touch-cat-right]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#BrXpdQvwso3LPuxebCic7yexnZb
[touch-cat-left]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#XJKFduVLvoAxhHxUlJ7cC5bpniA
[touch-dog-idle]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#CzXAdbjpcoi6PYx794FcSAX0nag
[touch-dog-center]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#CUyddESfyoHNubxbNTLc1q43nob
[touch-dog-right]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#QhqIdPhSGorMPMxDWzgcuAaWnce
[touch-dog-left]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#RLYkd7nQ1ocoemxnOL8coIj9nnb
[nfc-01]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#YR4KdGxhdoYHEtxcMPEcd4vnnMf
[nfc-02]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#OBq5damRdoJFQzxVMT3cn3RenWf
[nfc-03]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#JlfAdBsoDo2vJ4xGYP6c41Tin9e
[nfc-04]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#BIBEdiGEVo5WYix6iYAcPT6NnLg
[nfc-05]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#LKN9d6stGoHYsix15ixcDi56nFg
[nfc-06]: https://my-ichery.feishu.cn/wiki/XMP3wuPqPiFSqjkHt44cSaRInac#TcwHd7s65oTgVyxP2sMcJeyPnmc
