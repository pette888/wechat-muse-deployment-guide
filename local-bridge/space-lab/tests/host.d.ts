// Type-check only. Muse supplies its own SDK in a private TypeScript Space.
declare module "@hatch/space-sdk" {
  import type { BetterSQLite3Database } from "drizzle-orm/better-sqlite3";
  import { z } from "zod";
  export { z };
  export type Ctx = {db:<T extends Record<string,unknown>>()=>BetterSQLite3Database<T>;
    agent:{spawnTask:(m:string,o:{expectsAction:string})=>Promise<{ok:boolean}>}};
  export type ActionsModule=Record<string,unknown>;
  export function defineAction<A extends z.ZodType,B extends z.ZodType>(def:{
    description:string,request:A,response:B,handler:(ctx:Ctx,args:z.output<A>)=>Promise<z.output<B>>
  }):{request:A,response:B};
}
declare module "@hatch/space-sdk/client" {
  import type { z } from "zod";
  export function createActionClient<T extends Record<string,{request:z.ZodType,response:z.ZodType}>>():
    {[K in keyof T]:(a:z.input<T[K]["request"]>)=>Promise<z.output<T[K]["response"]>>};
}
