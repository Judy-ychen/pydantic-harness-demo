import test from 'node:test';
import assert from 'node:assert/strict';
import {composerProps, currentTurn, inactiveQuestionLabel, pendingQuestions, pick, choiceAnswer} from './askUser.mjs';

const style = {header:' 风格 ', question:'想要哪种风格？', options:[{label:'茶室'},{label:'极简'}]};
const features = {header:'功能', question:'展示哪些功能？', multi_select:true,
  options:[{label:'图、文'},{label:'价格：元'}]};
const task = {pending:{
  home:{questions:[style,features]},
  details:{questions:[{...style,question:'详情页用哪种风格？'}]},
}};

test('interrupted historical questions do not look like live tools', () => {
  const running = {status:'running',done:false};
  const messages = [{metadata:{createdAt:1},toolCalls:[{id:'old'}]}];
  assert.match(inactiveQuestionLabel(null,null,messages,'old'), /已中断/);
  assert.match(inactiveQuestionLabel(running,null,messages,'old'), /已中断/);
  assert.match(inactiveQuestionLabel(running,null,messages,'new'), /正在准备/);
  assert.match(inactiveQuestionLabel(null,'done',messages,'old'), /已回答/);
});

test('multiple cards share one submission, including repeated headers and punctuation in labels', () => {
  const questions = pendingQuestions(task);
  const [home,options,details] = questions;
  assert.equal(composerProps(questions),null);
  let choices = pick(pick({},home,'极简'),details,'极简');
  choices = pick(choices,home,'茶室');
  assert.equal(choiceAnswer(questions,choices),null);
  choices = pick(choices,options,'图、文');
  assert.equal(choiceAnswer(questions,pick(choices,options,'图、文')),null);
  const answer = choiceAnswer(questions,pick(choices,options,'价格：元'));
  assert.deepEqual(answer.askUser,{
    home:{风格:['茶室'],功能:['图、文','价格：元']},details:{风格:['极简']},
  });
  assert.match(answer.text,/详情页用哪种风格？ 极简/);
});

test('single-question text is bound by call ID and header, including custom answers to multi-select', () => {
  assert.deepEqual(composerProps([]),{});
  const questions = pendingQuestions({pending:{one:{questions:[features]}}});
  assert.deepEqual(composerProps(questions),{askUser:{one:{功能:null}}});
  assert.deepEqual(pendingQuestions({...task,active:{done:false}}),[]);
  assert.equal(choiceAnswer(pendingQuestions({pending:{newId:{questions:[style]}}}),
    {oldId:{风格:['茶室']}}),null);
});

test('AG-UI carries only this answer and the current user message, preserving attachment metadata', () => {
  const askUser = {home:{风格:null}};
  const reply = {role:'user',content:[{type:'text',text:'请参考图片'},{type:'image',source:{type:'data'}}],
    metadata:{pageReferences:[{number:2}]}};
  const wire = currentTurn({threadId:'demo',messages:[{role:'assistant',content:'old'},reply],
    context:[1],tools:[1],state:{old:1},forwardedProps:{askUser,other:'ignore'}});
  assert.deepEqual(wire,{threadId:'demo',messages:[reply],context:[],tools:[],state:{},forwardedProps:{askUser}});
  assert.deepEqual(currentTurn({messages:[reply]}).forwardedProps,{});
});

test('a normal prompt, a bound answer and a legacy message stay distinguishable on the wire', () => {
  const messages = [{role:'user',content:'换成深色'}];
  for (const props of [{expectedPendingRunId:null},
      {expectedPendingRunId:'turn-1',askUser:{pick:{风格:null}}}, {}]) {
    const body = currentTurn({messages,forwardedProps:{...props,ignore:true}});
    assert.deepEqual(JSON.parse(JSON.stringify(body)).forwardedProps,props);
  }
});
