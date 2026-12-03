import type { NextConfig } from "next";

// 开发与试点部署：把 /api 代理到后端，保持同源 cookie。生产可改为反向代理。
const API = process.env.BEACON_API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  // /api 代理默认 30 秒超时；Overture 首次下载、全量 FSA 同步、批量抓取都可能更久，超时后前端只会看到 Internal Server Error
  experimental: {
    proxyTimeout: 10 * 60 * 1000,
    // Next 15 的 rewrite 代理会把请求体整体克隆缓冲，默认 10 MB 会截断较大的上传，
    // 原 Content-Length 却仍传给 API，导致后端等待剩余数据直至断连。
    // APK 已改为 2 MiB 分段上传，菜单文件上限 20 MB；这里留足 multipart 余量即可，
    // 不再为每个未登录请求缓冲高达 256 MB。API 仍负责权限、大小与签名校验。
    middlewareClientMaxBodySize: "32mb",
  },
  async redirects() {
    return [{
      source: "/settings",
      has: [{ type: "query", key: "section", value: "(?:mobile|manual)" }],
      missing: [{ type: "query", key: "gmail" }],
      destination: "/devices",
      permanent: false,
    }];
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API}/api/:path*` }];
  },
};

export default nextConfig;
