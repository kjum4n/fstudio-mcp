using System;using System.IO;using System.Linq;using System.Reflection;using System.Runtime.Serialization;using System.Xml.Linq;
class Probe {
 [STAThread]static int Main(string[] args){
 string bin=Path.GetFullPath(args[0]);AppDomain.CurrentDomain.AssemblyResolve+=(s,e)=>{string f=Path.Combine(bin,new AssemblyName(e.Name).Name+".dll");return File.Exists(f)?Assembly.LoadFrom(f):null;};
 var a=Assembly.LoadFrom(Path.Combine(bin,"Flexem.Studio.Dtos.dll"));var types=a.GetTypes();int errors=0,passed=0;
 foreach(var f in Directory.GetFiles(args[1],"*",SearchOption.AllDirectories).Where(x=>x.EndsWith(".cfg")||x.EndsWith(".wcfg")||x.EndsWith(".fsprj"))){
  if(f.Contains("Backups"))continue;
  try{
   var xml=XDocument.Load(f);var name=xml.Root.Name.LocalName;
   var t=types.FirstOrDefault(x=>{var dc=(DataContractAttribute)Attribute.GetCustomAttribute(x,typeof(DataContractAttribute));return dc!=null&&(dc.Name==name||x.Name==name+"Dto");});
   if(t==null){Console.WriteLine("SKIP "+name+" "+f);continue;}
   var ds=new DataContractSerializer(t);
   object o;using(var st=File.OpenRead(f)){o=ds.ReadObject(st);}
   Console.WriteLine("PASS "+name+" "+f);passed++;
  }catch(Exception e){Console.WriteLine("FAIL "+f+" "+e.Message);errors++;}
 }
 Console.WriteLine("TOTAL passed="+passed+" errors="+errors);return errors==0?0:1;
 }
}
