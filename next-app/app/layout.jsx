import "./globals.css";
import PreviewAnnotations from "./PreviewAnnotations";

export const metadata = {
  title: "山间茶事",
  description: "浏览茶品、筛选口味和试用茶篮的 Next.js 示例商店。",
};

export default function RootLayout({ children }) {
  return <html lang="zh-CN"><body>{children}<PreviewAnnotations /></body></html>;
}
