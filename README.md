# cc-sparsemap-lab

稀疏映射台（系统与存储 · 稀疏区段与 LBA 映射）。

- 栈：FastAPI + Uvicorn，多页 HTML，左侧钢青导航轨，SQLite
- 登录：用户名 admin，密码 admin123
- 端口：15100
- 主链：卷册登记 → 区段分配 → 打洞回收 → 区段日志提交 → 校验扫描 → 快照钉 → 升正放行
- 扇区 512 字节，区段和打洞粒度都是 8 扇区

```powershell
cd claude-workspace/cc-sparsemap-lab
docker compose up -d --build
```

打开 http://127.0.0.1:15100/login

自检：

```powershell
python ../scripts/_baseline_thickness.py cc-sparsemap-lab
python ../scripts/_smoke_lab_access.py --dir .
```
