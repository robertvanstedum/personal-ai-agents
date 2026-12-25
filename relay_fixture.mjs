// The real relay on loopback. All provider I/O terminates in this process.
import {server} from './docker/mc-agent/relay_v2.mjs'
let index = 0
let releaseOther
global.fetch = async (_, {signal}) => {
  const id = ++index
  const content = JSON.stringify({choices:[{index:0,delta:{content:'REPLY_'+id},finish_reason:(id === 1 || id === 4) ? null : 'stop'}]})
  return new Response(new ReadableStream({
    start(c) {
      const emit = text => c.enqueue(new TextEncoder().encode(text))
      emit('data: '+content+'\n\n')
      if (id === 1) {
        signal.addEventListener('abort', () => {
          c.error(new Error('cancelled'))
          releaseOther?.()
        }, {once:true})
      } else if (id === 4) {
        // Chat B can only finish after the relay receives Stop for A.
        releaseOther = () => {
          emit('data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
          c.close()
        }
      } else {
        emit('data: [DONE]\n\n')
        c.close()
      }
    }
  }),{headers:{'content-type':'text/event-stream'}})
}
server.listen(0,'127.0.0.1',()=>console.log(server.address().port))
