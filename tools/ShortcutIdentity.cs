using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

namespace UpscaleBridge
{
    public static class ShortcutIdentity
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct PropertyKey { public Guid format; public uint id; }
        [StructLayout(LayoutKind.Explicit, Size = 24)]
        private struct PropertyValue
        {
            [FieldOffset(0)] public ushort type;
            [FieldOffset(8)] public IntPtr text;
        }
        [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
        private class ShellLink { }
        [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface PropertyStore
        {
            void GetCount(out uint count);
            void GetAt(uint index, out PropertyKey key);
            void GetValue(ref PropertyKey key, out PropertyValue value);
            void SetValue(ref PropertyKey key, ref PropertyValue value);
            void Commit();
        }
        [DllImport("ole32.dll")]
        private static extern int PropVariantClear(ref PropertyValue value);
        private static PropertyKey AppIdKey()
        {
            return new PropertyKey { format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), id = 5 };
        }
        public static void SetAppId(string path, string appId)
        {
            object link = new ShellLink();
            var value = new PropertyValue { type = 31, text = Marshal.StringToCoTaskMemUni(appId) };
            try
            {
                var file = (IPersistFile)link;
                file.Load(path, 2);
                var store = (PropertyStore)link;
                var key = AppIdKey();
                store.SetValue(ref key, ref value);
                store.Commit();
                file.Save(path, true);
            }
            finally { PropVariantClear(ref value); Marshal.FinalReleaseComObject(link); }
            if (ReadAppId(path) != appId) throw new InvalidOperationException("Windows did not save the taskbar identity.");
        }
        public static string ReadAppId(string path)
        {
            object link = new ShellLink();
            var value = new PropertyValue();
            try
            {
                ((IPersistFile)link).Load(path, 0);
                var key = AppIdKey();
                ((PropertyStore)link).GetValue(ref key, out value);
                return value.type == 31 ? Marshal.PtrToStringUni(value.text) : null;
            }
            finally { PropVariantClear(ref value); Marshal.FinalReleaseComObject(link); }
        }
    }
}
