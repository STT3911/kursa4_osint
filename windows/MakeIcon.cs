using System;
using System.IO;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;

class MakeIcon
{
    static byte[] Render(int size)
    {
        using (var bitmap = new Bitmap(size, size))
        using (var g = Graphics.FromImage(bitmap))
        using (var path = new GraphicsPath())
        using (var pen = new Pen(Color.FromArgb(83, 213, 189), 17))
        using (var ink = new SolidBrush(Color.FromArgb(12, 20, 30)))
        using (var output = new MemoryStream())
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.ScaleTransform(size / 256f, size / 256f);
            path.AddArc(4, 4, 92, 92, 180, 90);
            path.AddArc(160, 4, 92, 92, 270, 90);
            path.AddArc(160, 160, 92, 92, 0, 90);
            path.AddArc(4, 160, 92, 92, 90, 90);
            path.CloseFigure();
            g.FillPath(ink, path);
            g.DrawEllipse(pen, 46, 46, 164, 164);
            g.DrawLine(pen, 66, 182, 128, 128);
            g.DrawLine(pen, 128, 128, 190, 74);
            g.FillEllipse(Brushes.White, 101, 101, 54, 54);
            g.FillEllipse(Brushes.White, 43, 159, 46, 46);
            g.FillEllipse(Brushes.White, 167, 51, 46, 46);
            bitmap.Save(output, ImageFormat.Png);
            return output.ToArray();
        }
    }

    static void Main(string[] args)
    {
        int[] sizes = { 16, 24, 32, 48, 64, 128, 256 };
        var frames = Array.ConvertAll(sizes, Render);
        using (var file = new BinaryWriter(File.Create(args[0])))
        {
            file.Write((short)0);
            file.Write((short)1);
            file.Write((short)sizes.Length);
            int offset = 6 + sizes.Length * 16;
            for (int i = 0; i < sizes.Length; i++)
            {
                file.Write((byte)sizes[i]);
                file.Write((byte)sizes[i]);
                file.Write((short)0);
                file.Write((short)1);
                file.Write((short)32);
                file.Write(frames[i].Length);
                file.Write(offset);
                offset += frames[i].Length;
            }
            foreach (var frame in frames) file.Write(frame);
        }
    }
}
